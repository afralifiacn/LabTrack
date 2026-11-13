"""Transactional incident reporting and equipment-status derivation services."""

from __future__ import annotations

import math
import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import (
    Permission,
    get_user_role,
    require_user_permission,
)
from app.core.timezone import parse_wib_datetime
from app.models import (
    Equipment,
    EquipmentCondition,
    EquipmentIncident,
    FundingSource,
    IncidentActionType,
    IncidentLog,
    IncidentSeverity,
    IncidentStatus,
    OperationalStatus,
    ProposalApprovalStatus,
    RepairProposal,
    ResolutionType,
    ResponsibilityVerdict,
    User,
    UserRole,
)
from app.services.authorization import (
    get_scoped_equipment,
    get_scoped_incident,
    scope_incidents_query,
    scope_repair_proposals_query,
)


MAX_DESCRIPTION_LENGTH = 4000
LOCK_BUSY_MESSAGE = "Incident update is busy. Please retry."
COMPLETION_FINAL_CONDITIONS = frozenset(
    {
        EquipmentCondition.EXCELLENT.value,
        EquipmentCondition.GOOD.value,
        EquipmentCondition.FAIR.value,
    }
)


@dataclass(frozen=True)
class EquipmentStatusEvaluation:
    """Authoritative equipment status and whether incident controls apply."""

    derived_status: str
    is_constrained: bool


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _required_text(value: object, field: str, max_length: int) -> str:
    if value is None:
        raise _invalid(f"{field} is required.")
    if not isinstance(value, str):
        raise _invalid(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        raise _invalid(f"{field} is required.")
    if len(cleaned) > max_length:
        raise _invalid(f"{field} must be at most {max_length} characters.")
    return cleaned


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _invalid(f"{field} must be a positive integer.")
    return value


def _optional_text(value: object, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise _invalid(f"{field} must be at most {max_length} characters.")
    return cleaned


def _nonnegative_finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{field} must be a finite nonnegative number.")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise _invalid(
            f"{field} must be a finite nonnegative number."
        ) from exc
    if not math.isfinite(number) or number < 0:
        raise _invalid(f"{field} must be a finite nonnegative number.")
    return number


def _enum_value(value: object, enum_type: type[Enum], field: str) -> str:
    if isinstance(value, enum_type):
        return value.value
    if isinstance(value, str):
        try:
            return enum_type(value).value
        except ValueError as exc:
            raise _invalid(f"Invalid {field}.") from exc
    raise _invalid(f"Invalid {field}.")


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _actor_id(actor: User | None) -> int:
    """Capture the actor's primary key before the session transaction is reset."""
    if not isinstance(actor, User):
        raise HTTPException(status_code=401, detail="Authentication required.")
    actor_id = actor.id
    if isinstance(actor_id, bool) or not isinstance(actor_id, int) or actor_id <= 0:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return actor_id


def _reload_actor(
    db: Session,
    actor_id: int,
    permission: Permission,
) -> User:
    """Reload the actor inside the current transaction and recheck permission."""
    db_actor = db.get(User, actor_id, populate_existing=True)
    if db_actor is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return require_user_permission(db_actor, permission)


def _parse_incident_datetime(value: object) -> datetime:
    try:
        return parse_wib_datetime(value)
    except ValueError as exc:
        raise _invalid("incident_date must be a valid WIB datetime.") from exc


def _ensure_clean(db: Session) -> None:
    """Refuse to discard uncommitted caller changes while acquiring the lock."""
    if db.new or db.dirty or db.deleted:
        raise RuntimeError(
            "Incident transitions require a session with no pending changes."
        )


def _is_lock_error(exc: OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


@contextmanager
def _immediate_transaction(db: Session):
    """Acquire SQLite's write lock up front, then commit or roll back atomically."""
    _ensure_clean(db)
    db.rollback()
    try:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if _is_lock_error(exc):
            raise HTTPException(status_code=409, detail=LOCK_BUSY_MESSAGE) from exc
        raise
    except Exception:
        db.rollback()
        raise


def _open_incidents(db: Session, equipment_id: int) -> list[EquipmentIncident]:
    statement = (
        select(EquipmentIncident)
        .where(
            EquipmentIncident.equipment_id == equipment_id,
            EquipmentIncident.status != IncidentStatus.CLOSED.value,
        )
        .order_by(EquipmentIncident.id)
        .execution_options(populate_existing=True)
    )
    return list(db.scalars(statement).all())


def _active_approved_repair_exists(db: Session, equipment_id: int) -> bool:
    statement = (
        select(RepairProposal.id)
        .join(
            EquipmentIncident,
            EquipmentIncident.id == RepairProposal.incident_id,
        )
        .where(
            EquipmentIncident.equipment_id == equipment_id,
            EquipmentIncident.status != IncidentStatus.CLOSED.value,
            RepairProposal.approval_status == ProposalApprovalStatus.APPROVED.value,
        )
        .limit(1)
    )
    return db.scalar(statement) is not None


def _pending_proposal_exists(db: Session, incident_id: int) -> bool:
    statement = (
        select(RepairProposal.id)
        .where(
            RepairProposal.incident_id == incident_id,
            RepairProposal.approval_status
            == ProposalApprovalStatus.PENDING_APPROVAL.value,
        )
        .limit(1)
    )
    return db.scalar(statement) is not None


def _proposal_for_incident(
    db: Session,
    incident: EquipmentIncident,
    proposal_id: int,
) -> RepairProposal:
    proposal = db.get(RepairProposal, proposal_id, populate_existing=True)
    if proposal is None or proposal.incident_id != incident.id:
        raise HTTPException(status_code=404, detail="Resource not found.")
    return proposal


def _proposal_kind(resolution_type: str) -> str:
    if resolution_type == ResolutionType.EQUIPMENT_REPLACEMENT.value:
        return "Replacement"
    if resolution_type == ResolutionType.VENDOR_SERVICE.value:
        return "Vendor service"
    return "Repair"


def _completion_resolution_type(
    db: Session,
    incident: EquipmentIncident,
    requested: object,
) -> str:
    """Resolve the completion pathway, defaulting to an approved proposal."""
    if requested is not None:
        return _enum_value(requested, ResolutionType, "resolution_type")

    proposal = db.scalar(
        select(RepairProposal)
        .where(
            RepairProposal.incident_id == incident.id,
            RepairProposal.approval_status
            == ProposalApprovalStatus.APPROVED.value,
        )
        .order_by(RepairProposal.id.desc())
        .limit(1)
    )
    if proposal is not None:
        try:
            return ResolutionType(proposal.proposed_resolution_type).value
        except (TypeError, ValueError):
            pass
    return ResolutionType.INTERNAL_REPAIR.value


def _assessment_is_complete(incident: EquipmentIncident) -> bool:
    findings = incident.technical_findings
    if not isinstance(findings, str) or not findings.strip():
        return False
    try:
        IncidentSeverity(incident.verified_severity)
    except (TypeError, ValueError):
        return False
    try:
        verdict = ResponsibilityVerdict(incident.responsibility_verdict)
    except (TypeError, ValueError):
        return False
    return verdict is not ResponsibilityVerdict.PENDING_ASSESSMENT


def _effective_severity(incident: EquipmentIncident) -> str:
    severity = incident.verified_severity or incident.initial_severity
    if isinstance(severity, IncidentSeverity):
        return severity.value
    return severity


def _derive_operational_status(
    equipment: Equipment,
    open_incidents: list[EquipmentIncident],
    has_active_approved_repair: bool,
) -> str:
    """Apply the approved equipment-status precedence without side effects."""
    if has_active_approved_repair:
        return OperationalStatus.UNDER_MAINTENANCE.value
    if any(
        _effective_severity(incident) == IncidentSeverity.CRITICAL.value
        for incident in open_incidents
    ):
        return OperationalStatus.OUT_OF_SERVICE.value
    if equipment.is_manually_restricted:
        return OperationalStatus.OUT_OF_SERVICE.value
    if open_incidents:
        return OperationalStatus.NEEDS_INSPECTION.value
    return OperationalStatus.AVAILABLE.value


def evaluate_equipment_status(
    db: Session,
    equipment: Equipment,
) -> EquipmentStatusEvaluation:
    """Evaluate the authoritative status from incidents, repairs, and manual flags.

    This is the single source of truth shared by incident services and the
    inventory edit guard. It intentionally never mutates the equipment.
    """
    open_incidents = _open_incidents(db, equipment.id)
    has_active_approved_repair = _active_approved_repair_exists(db, equipment.id)
    return EquipmentStatusEvaluation(
        derived_status=_derive_operational_status(
            equipment,
            open_incidents,
            has_active_approved_repair,
        ),
        is_constrained=bool(open_incidents)
        or has_active_approved_repair
        or equipment.is_manually_restricted,
    )


def _preserve_restrictive_status(
    previous_status: str,
    severity: str,
    derived_status: str,
) -> str:
    """Keep an existing restrictive status when a minor/moderate report derives lower.

    This protection is intentionally reporting-specific. The read-only
    ``evaluate_equipment_status`` precedence remains authoritative for every
    other transition.
    """
    if (
        severity in (IncidentSeverity.MINOR.value, IncidentSeverity.MODERATE.value)
        and previous_status
        in (
            OperationalStatus.OUT_OF_SERVICE.value,
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        and derived_status
        in (
            OperationalStatus.NEEDS_INSPECTION.value,
            OperationalStatus.AVAILABLE.value,
        )
    ):
        return previous_status
    return derived_status


def _append_log(
    db: Session,
    incident: EquipmentIncident,
    actor: User,
    action_type: IncidentActionType,
    summary: str,
    timestamp: datetime,
) -> IncidentLog:
    log = IncidentLog(
        incident_id=incident.id,
        actor_id=actor.id,
        action_type=action_type.value,
        summary=summary,
        timestamp=timestamp,
    )
    db.add(log)
    return log


def _set_equipment_status(
    db: Session,
    equipment: Equipment,
    incident: EquipmentIncident,
    actor: User,
    new_status: str,
    timestamp: datetime,
    reason: str,
    action_type: IncidentActionType,
) -> bool:
    """Apply one status transition and log it only when the value changes."""
    previous_status = equipment.operational_status
    if previous_status == new_status:
        return False
    equipment.operational_status = new_status
    _append_log(
        db,
        incident,
        actor,
        action_type,
        (
            f"Equipment status changed from {previous_status} to {new_status}. "
            f"{reason}"
        ).strip(),
        timestamp,
    )
    return True


def _apply_equipment_status(
    db: Session,
    equipment: Equipment,
    incident: EquipmentIncident,
    actor: User,
    timestamp: datetime,
    reason: str,
) -> bool:
    """Derive and apply the authoritative status for a non-report transition."""
    evaluation = evaluate_equipment_status(db, equipment)
    return _set_equipment_status(
        db,
        equipment,
        incident,
        actor,
        evaluation.derived_status,
        timestamp,
        reason,
        IncidentActionType.EQUIPMENT_STATUS_CHANGED,
    )


def create_incident(
    db: Session,
    actor: User | None,
    *,
    equipment_id: object,
    incident_date: object,
    initial_severity: object,
    description: object,
    now: datetime | None = None,
) -> EquipmentIncident:
    """Create a blame-free report and derive equipment status atomically."""
    actor_id = _actor_id(actor)
    equipment_id = _positive_int(equipment_id, "equipment_id")
    parsed_incident_date = _parse_incident_datetime(incident_date)
    cleaned_severity = _enum_value(
        initial_severity,
        IncidentSeverity,
        "initial_severity",
    )
    cleaned_description = _required_text(
        description,
        "description",
        MAX_DESCRIPTION_LENGTH,
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    if parsed_incident_date > timestamp:
        raise _invalid("incident_date cannot be in the future.")

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.REPORT_INCIDENT,
        )
        equipment = get_scoped_equipment(db, resolved_actor, equipment_id)
        if equipment.archived_at is not None:
            raise HTTPException(
                status_code=409,
                detail="Archived equipment cannot receive incident reports.",
            )

        incident = EquipmentIncident(
            equipment_id=equipment.id,
            laboratory_id=equipment.laboratory_id,
            reported_by_id=resolved_actor.id,
            incident_date=parsed_incident_date,
            initial_severity=cleaned_severity,
            description=cleaned_description,
            status=IncidentStatus.REPORTED.value,
            responsibility_verdict=ResponsibilityVerdict.PENDING_ASSESSMENT.value,
            created_at=timestamp,
        )
        db.add(incident)
        db.flush()

        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.REPORTED,
            f"Incident reported with initial severity {cleaned_severity}.",
            timestamp,
        )

        previous_status = equipment.operational_status
        evaluation = evaluate_equipment_status(db, equipment)
        target_status = _preserve_restrictive_status(
            previous_status,
            cleaned_severity,
            evaluation.derived_status,
        )
        if cleaned_severity == IncidentSeverity.CRITICAL.value:
            action_type = IncidentActionType.AUTO_RESTRICTED
        elif target_status == OperationalStatus.NEEDS_INSPECTION.value:
            action_type = IncidentActionType.FLAGGED_INSPECTION
        else:
            action_type = IncidentActionType.EQUIPMENT_STATUS_CHANGED
        _set_equipment_status(
            db,
            equipment,
            incident,
            resolved_actor,
            target_status,
            timestamp,
            "Status derived from all open incidents and active repairs.",
            action_type,
        )

    return incident


def assess_incident(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    technical_findings: object,
    verified_severity: object,
    responsibility_verdict: object,
    responsibility_notes: object = None,
    now: datetime | None = None,
) -> EquipmentIncident:
    """Record a Laboran technical assessment and recalculate equipment status.

    Responsibility data is stored for internal Admin/Laboran use only. The
    incident log intentionally carries a safe technical summary without the
    verdict or responsibility notes.
    """
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    cleaned_findings = _required_text(
        technical_findings,
        "technical_findings",
        MAX_DESCRIPTION_LENGTH,
    )
    cleaned_severity = _enum_value(
        verified_severity,
        IncidentSeverity,
        "verified_severity",
    )
    cleaned_verdict = _enum_value(
        responsibility_verdict,
        ResponsibilityVerdict,
        "responsibility_verdict",
    )
    if cleaned_verdict == ResponsibilityVerdict.PENDING_ASSESSMENT.value:
        raise _invalid(
            "responsibility_verdict must be determined during assessment."
        )
    cleaned_notes = _optional_text(
        responsibility_notes,
        "responsibility_notes",
        MAX_DESCRIPTION_LENGTH,
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.ASSESS_INCIDENTS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        if incident.status not in (
            IncidentStatus.REPORTED.value,
            IncidentStatus.UNDER_ASSESSMENT.value,
        ):
            raise HTTPException(
                status_code=409,
                detail="Incident cannot be assessed in its current status.",
            )

        is_reassessment = incident.status == IncidentStatus.UNDER_ASSESSMENT.value
        incident.technical_findings = cleaned_findings
        incident.verified_severity = cleaned_severity
        incident.responsibility_verdict = cleaned_verdict
        incident.responsibility_notes = cleaned_notes
        incident.assessed_by_id = resolved_actor.id
        incident.assessed_at = timestamp
        incident.responsibility_determined_by_id = resolved_actor.id
        incident.responsibility_determined_at = timestamp
        incident.status = IncidentStatus.UNDER_ASSESSMENT.value
        db.flush()

        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.ASSESSED,
            (
                "Technical assessment updated."
                if is_reassessment
                else "Technical assessment recorded."
            )
            + f" Verified severity: {cleaned_severity}.",
            timestamp,
        )
        _apply_equipment_status(
            db,
            incident.equipment,
            incident,
            resolved_actor,
            timestamp,
            "Status recalculated after technical assessment.",
        )

    return incident


def restrict_incident_equipment(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    reason: object,
    now: datetime | None = None,
) -> EquipmentIncident:
    """Manually restrict the incident's equipment and record the reason."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    cleaned_reason = _required_text(reason, "reason", MAX_DESCRIPTION_LENGTH)
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.ASSESS_INCIDENTS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        if incident.status == IncidentStatus.CLOSED.value:
            raise HTTPException(
                status_code=409,
                detail="Closed incidents cannot change equipment restrictions.",
            )

        equipment = incident.equipment
        equipment.is_manually_restricted = True
        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.EQUIPMENT_RESTRICTED,
            f"Equipment manually restricted. Reason: {cleaned_reason}",
            timestamp,
        )
        _apply_equipment_status(
            db,
            equipment,
            incident,
            resolved_actor,
            timestamp,
            "Status recalculated after manual restriction.",
        )

    return incident


def restore_incident_equipment(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    note: object = None,
    now: datetime | None = None,
) -> EquipmentIncident:
    """Explicitly clear a manual restriction when no other control requires it."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    cleaned_note = _optional_text(note, "note", MAX_DESCRIPTION_LENGTH)
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.ASSESS_INCIDENTS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        if incident.status == IncidentStatus.CLOSED.value:
            raise HTTPException(
                status_code=409,
                detail="Closed incidents cannot change equipment restrictions.",
            )

        equipment = incident.equipment
        open_incidents = _open_incidents(db, equipment.id)
        if _active_approved_repair_exists(db, equipment.id):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Equipment has an active approved repair and cannot be "
                    "restored."
                ),
            )
        if any(
            _effective_severity(open_incident)
            == IncidentSeverity.CRITICAL.value
            for open_incident in open_incidents
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "An open critical incident still requires the equipment "
                    "to remain out of service."
                ),
            )

        equipment.is_manually_restricted = False
        summary = "Equipment manual restriction cleared."
        if cleaned_note:
            summary = f"{summary} Note: {cleaned_note}"
        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.EQUIPMENT_UNRESTRICTED,
            summary,
            timestamp,
        )
        _apply_equipment_status(
            db,
            equipment,
            incident,
            resolved_actor,
            timestamp,
            "Status recalculated after manual restriction was cleared.",
        )

    return incident


def create_repair_proposal(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    proposed_resolution_type: object,
    proposal_notes: object,
    proposed_estimated_cost: object,
    proposed_funding_source: object,
    now: datetime | None = None,
) -> RepairProposal:
    """Submit one pending repair or replacement proposal for an assessed incident."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    cleaned_resolution = _enum_value(
        proposed_resolution_type,
        ResolutionType,
        "proposed_resolution_type",
    )
    cleaned_notes = _required_text(
        proposal_notes,
        "proposal_notes",
        MAX_DESCRIPTION_LENGTH,
    )
    cleaned_cost = _nonnegative_finite_number(
        proposed_estimated_cost,
        "proposed_estimated_cost",
    )
    cleaned_funding = _enum_value(
        proposed_funding_source,
        FundingSource,
        "proposed_funding_source",
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.CREATE_REPAIR_PROPOSAL,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        if incident.status != IncidentStatus.UNDER_ASSESSMENT.value:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Repair proposals require an incident under assessment."
                ),
            )
        if not _assessment_is_complete(incident):
            raise HTTPException(
                status_code=409,
                detail=(
                    "The incident assessment must be completed before a "
                    "proposal can be submitted."
                ),
            )
        if _pending_proposal_exists(db, incident.id):
            raise HTTPException(
                status_code=409,
                detail="A pending proposal already exists for this incident.",
            )

        proposal = RepairProposal(
            incident_id=incident.id,
            proposed_resolution_type=cleaned_resolution,
            proposed_estimated_cost=cleaned_cost,
            proposed_funding_source=cleaned_funding,
            proposal_notes=cleaned_notes,
            created_by_id=resolved_actor.id,
            approval_status=ProposalApprovalStatus.PENDING_APPROVAL.value,
            created_at=timestamp,
        )
        db.add(proposal)
        incident.status = IncidentStatus.PROPOSAL_SUBMITTED.value
        db.flush()

        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.PROPOSAL_CREATED,
            (
                f"{_proposal_kind(cleaned_resolution)} proposal submitted for "
                "administrative review."
            ),
            timestamp,
        )

    return proposal


def approve_repair_proposal(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    proposal_id: object,
    final_approved_cost: object,
    final_funding_source: object,
    admin_notes: object = None,
    now: datetime | None = None,
) -> RepairProposal:
    """Approve one pending proposal and move the incident into repair."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    proposal_id = _positive_int(proposal_id, "proposal_id")
    cleaned_cost = _nonnegative_finite_number(
        final_approved_cost,
        "final_approved_cost",
    )
    cleaned_funding = _enum_value(
        final_funding_source,
        FundingSource,
        "final_funding_source",
    )
    cleaned_notes = _optional_text(
        admin_notes,
        "admin_notes",
        MAX_DESCRIPTION_LENGTH,
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.APPROVE_REPAIR_PROPOSALS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        proposal = _proposal_for_incident(db, incident, proposal_id)
        if (
            proposal.approval_status
            != ProposalApprovalStatus.PENDING_APPROVAL.value
        ):
            raise HTTPException(
                status_code=409,
                detail="Only pending proposals can be approved.",
            )

        proposal.final_approved_cost = cleaned_cost
        proposal.final_funding_source = cleaned_funding
        proposal.admin_notes = cleaned_notes
        proposal.approval_status = ProposalApprovalStatus.APPROVED.value
        proposal.decided_by_id = resolved_actor.id
        proposal.decided_at = timestamp
        incident.status = IncidentStatus.REPAIR_IN_PROGRESS.value
        db.flush()

        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.PROPOSAL_APPROVED,
            (
                f"{_proposal_kind(proposal.proposed_resolution_type)} proposal "
                "approved. Equipment status recalculated."
            ),
            timestamp,
        )
        _apply_equipment_status(
            db,
            incident.equipment,
            incident,
            resolved_actor,
            timestamp,
            "Status recalculated after repair proposal approval.",
        )

    return proposal


def reject_repair_proposal(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    proposal_id: object,
    rejection_reason: object = None,
    admin_notes: object = None,
    now: datetime | None = None,
) -> RepairProposal:
    """Reject one pending proposal and return the incident to assessment."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    proposal_id = _positive_int(proposal_id, "proposal_id")
    rationale = rejection_reason if rejection_reason is not None else admin_notes
    cleaned_rationale = _required_text(
        rationale,
        "rejection_reason",
        MAX_DESCRIPTION_LENGTH,
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.APPROVE_REPAIR_PROPOSALS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        proposal = _proposal_for_incident(db, incident, proposal_id)
        if (
            proposal.approval_status
            != ProposalApprovalStatus.PENDING_APPROVAL.value
        ):
            raise HTTPException(
                status_code=409,
                detail="Only pending proposals can be rejected.",
            )

        proposal.admin_notes = cleaned_rationale
        proposal.approval_status = ProposalApprovalStatus.REJECTED.value
        proposal.decided_by_id = resolved_actor.id
        proposal.decided_at = timestamp
        incident.status = IncidentStatus.UNDER_ASSESSMENT.value
        db.flush()

        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.PROPOSAL_REJECTED,
            (
                f"{_proposal_kind(proposal.proposed_resolution_type)} proposal "
                "rejected. Incident returned to assessment."
            ),
            timestamp,
        )

    return proposal


def complete_incident(
    db: Session,
    actor: User | None,
    *,
    incident_id: object,
    final_condition: object,
    resolution_notes: object,
    resolution_type: object = None,
    now: datetime | None = None,
) -> EquipmentIncident:
    """Close a completed incident and recalculate equipment status atomically."""
    actor_id = _actor_id(actor)
    incident_id = _positive_int(incident_id, "incident_id")
    cleaned_condition = _enum_value(
        final_condition,
        EquipmentCondition,
        "final_condition",
    )
    if cleaned_condition not in COMPLETION_FINAL_CONDITIONS:
        raise _invalid("final_condition must be EXCELLENT, GOOD, or FAIR.")
    cleaned_notes = _required_text(
        resolution_notes,
        "resolution_notes",
        MAX_DESCRIPTION_LENGTH,
    )
    timestamp = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.ASSESS_INCIDENTS,
        )
        incident = get_scoped_incident(db, resolved_actor, incident_id)
        if incident.status not in (
            IncidentStatus.UNDER_ASSESSMENT.value,
            IncidentStatus.REPAIR_IN_PROGRESS.value,
        ):
            raise HTTPException(
                status_code=409,
                detail="Incident cannot be completed in its current status.",
            )

        resolved_resolution = _completion_resolution_type(
            db,
            incident,
            resolution_type,
        )
        equipment = incident.equipment
        incident.status = IncidentStatus.CLOSED.value
        equipment.condition = cleaned_condition
        db.flush()

        _apply_equipment_status(
            db,
            equipment,
            incident,
            resolved_actor,
            timestamp,
            "Status recalculated after incident closure.",
        )
        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.REPAIR_COMPLETED,
            (
                f"{_proposal_kind(resolved_resolution)} completed. "
                f"Resolution type: {resolved_resolution}. "
                f"Final condition: {cleaned_condition}. "
                f"Resolution notes: {cleaned_notes}"
            ),
            timestamp,
        )
        _append_log(
            db,
            incident,
            resolved_actor,
            IncidentActionType.CLOSED,
            f"Incident closed. Final condition: {cleaned_condition}.",
            timestamp,
        )

    return incident


# ---------------------------------------------------------------------------
# Read-side visibility helpers for incident pages.
#
# Students and Researchers only ever receive the ``IncidentView`` projection
# built with ``internal=False``. It omits responsibility data, assessor
# identity and time, repair proposals, manual-restriction events, and log
# actor identities, so those values never reach their template contexts.
# ---------------------------------------------------------------------------

REPORTER_TIMELINE_ACTIONS = frozenset(
    {
        IncidentActionType.REPORTED.value,
        IncidentActionType.AUTO_RESTRICTED.value,
        IncidentActionType.FLAGGED_INSPECTION.value,
        IncidentActionType.ASSESSED.value,
        IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
        IncidentActionType.REPAIR_COMPLETED.value,
        IncidentActionType.CLOSED.value,
    }
)
_STATUS_CHANGE_ACTIONS = frozenset(
    {
        IncidentActionType.AUTO_RESTRICTED.value,
        IncidentActionType.FLAGGED_INSPECTION.value,
        IncidentActionType.EQUIPMENT_STATUS_CHANGED.value,
    }
)
_COMPLETION_SUMMARY = re.compile(
    r"Resolution type: (?P<resolution_type>[A-Z_]+)\. "
    r"Final condition: (?P<final_condition>[A-Z_]+)\. "
    r"Resolution notes: (?P<notes>.*)\Z",
    re.DOTALL,
)
_CLOSED_SUMMARY = re.compile(r"Final condition: (?P<final_condition>[A-Z_]+)\.")


@dataclass(frozen=True)
class IncidentTimelineEntry:
    action_type: str
    summary: str
    timestamp: datetime
    actor_name: str | None = None


@dataclass(frozen=True)
class IncidentResolution:
    resolution_type: str | None
    final_condition: str | None
    resolution_notes: str | None


@dataclass(frozen=True)
class IncidentView:
    """Role-safe display data shared by incident list, detail, and history."""

    id: int
    equipment_id: int
    equipment_name: str
    equipment_asset_code: str
    laboratory_name: str
    laboratory_code: str
    incident_date: datetime
    created_at: datetime
    initial_severity: str
    verified_severity: str | None
    technical_findings: str | None
    description: str
    status: str
    reporter_name: str | None
    timeline: tuple[IncidentTimelineEntry, ...]
    resolution: IncidentResolution | None


def is_internal_incident_viewer(user: User) -> bool:
    """Return whether a user may see internal incident and proposal data."""
    return get_user_role(user) in (UserRole.ADMIN, UserRole.LAB_ASSISTANT)


def _sorted_logs(logs: list[IncidentLog]) -> list[IncidentLog]:
    return sorted(logs, key=lambda log: (_as_utc(log.timestamp), log.id))


def _reporter_summary(log: IncidentLog) -> str:
    if log.action_type in _STATUS_CHANGE_ACTIONS:
        # Keep only "Equipment status changed from X to Y." so the internal
        # cause (manual restriction, proposal approval) is not disclosed.
        first_sentence, separator, _ = log.summary.partition(". ")
        return first_sentence + "." if separator else log.summary
    return log.summary


def build_incident_timeline(
    logs: list[IncidentLog],
    *,
    internal: bool,
) -> tuple[IncidentTimelineEntry, ...]:
    """Return chronological log entries filtered for the viewer's role."""
    entries = []
    for log in _sorted_logs(logs):
        if internal:
            entries.append(
                IncidentTimelineEntry(
                    action_type=log.action_type,
                    summary=log.summary,
                    timestamp=log.timestamp,
                    actor_name=log.actor.name if log.actor else None,
                )
            )
        elif log.action_type in REPORTER_TIMELINE_ACTIONS:
            entries.append(
                IncidentTimelineEntry(
                    action_type=log.action_type,
                    summary=_reporter_summary(log),
                    timestamp=log.timestamp,
                )
            )
    return tuple(entries)


def incident_resolution(logs: list[IncidentLog]) -> IncidentResolution | None:
    """Recover completion details recorded in REPAIR_COMPLETED/CLOSED logs."""
    ordered = _sorted_logs(logs)
    for log in reversed(ordered):
        if log.action_type != IncidentActionType.REPAIR_COMPLETED.value:
            continue
        match = _COMPLETION_SUMMARY.search(log.summary)
        if match:
            return IncidentResolution(
                resolution_type=match.group("resolution_type"),
                final_condition=match.group("final_condition"),
                resolution_notes=match.group("notes").strip() or None,
            )
    for log in reversed(ordered):
        if log.action_type != IncidentActionType.CLOSED.value:
            continue
        match = _CLOSED_SUMMARY.search(log.summary)
        if match:
            return IncidentResolution(
                resolution_type=None,
                final_condition=match.group("final_condition"),
                resolution_notes=None,
            )
    return None


def build_incident_view(
    incident: EquipmentIncident,
    *,
    internal: bool,
    include_history: bool = False,
) -> IncidentView:
    """Project an incident into the fields its viewer is allowed to see."""
    equipment = incident.equipment
    laboratory = equipment.laboratory
    logs = list(incident.logs) if include_history else []
    return IncidentView(
        id=incident.id,
        equipment_id=equipment.id,
        equipment_name=equipment.name,
        equipment_asset_code=equipment.asset_code,
        laboratory_name=laboratory.name,
        laboratory_code=laboratory.code,
        incident_date=incident.incident_date,
        created_at=incident.created_at,
        initial_severity=incident.initial_severity,
        verified_severity=incident.verified_severity,
        technical_findings=incident.technical_findings,
        description=incident.description,
        status=incident.status,
        reporter_name=(
            incident.reported_by.name
            if internal and incident.reported_by is not None
            else None
        ),
        timeline=(
            build_incident_timeline(logs, internal=internal)
            if include_history
            else ()
        ),
        resolution=incident_resolution(logs) if include_history else None,
    )


def list_visible_incidents(
    db: Session,
    actor: User,
    *,
    equipment_id: int | None = None,
) -> list[EquipmentIncident]:
    """Return every incident in the actor's scope, newest report first."""
    require_user_permission(actor, Permission.VIEW_INCIDENTS)
    statement = scope_incidents_query(
        select(EquipmentIncident).options(
            selectinload(EquipmentIncident.equipment).selectinload(
                Equipment.laboratory
            ),
            selectinload(EquipmentIncident.reported_by),
        ),
        actor,
    )
    if equipment_id is not None:
        statement = statement.where(EquipmentIncident.equipment_id == equipment_id)
    statement = statement.order_by(
        EquipmentIncident.created_at.desc(),
        EquipmentIncident.id.desc(),
    )
    return list(db.scalars(statement).all())


def get_visible_incident(
    db: Session,
    actor: User,
    incident_id: int,
) -> EquipmentIncident:
    """Return one incident in the actor's scope or raise 403/404."""
    require_user_permission(actor, Permission.VIEW_INCIDENTS)
    return get_scoped_incident(db, actor, incident_id)


def list_incident_proposals(
    db: Session,
    actor: User,
    incident: EquipmentIncident,
) -> list[RepairProposal]:
    """Return proposal history for internal viewers; empty for everyone else."""
    if not is_internal_incident_viewer(actor):
        return []
    require_user_permission(actor, Permission.VIEW_REPAIR_PROPOSALS)
    statement = scope_repair_proposals_query(
        select(RepairProposal)
        .options(
            selectinload(RepairProposal.created_by),
            selectinload(RepairProposal.decided_by),
        )
        .where(RepairProposal.incident_id == incident.id),
        actor,
    ).order_by(RepairProposal.created_at.desc(), RepairProposal.id.desc())
    return list(db.scalars(statement).all())


def has_pending_proposal(db: Session, incident: EquipmentIncident) -> bool:
    return _pending_proposal_exists(db, incident.id)
