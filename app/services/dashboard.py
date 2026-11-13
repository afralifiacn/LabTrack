"""Read-only, role-scoped dashboard metrics.

Every query reuses the shared authorization scopes so a dashboard never shows
more than the matching list pages would. Archived inventory is excluded from
operational metrics.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import get_user_role
from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentSeverity,
    IncidentStatus,
    Laboratory,
    OperationalStatus,
    ProposalApprovalStatus,
    Reagent,
    RepairProposal,
    Reservation,
    ReservationStatus,
    User,
    UserRole,
)
from app.services.authorization import (
    scope_equipment_query,
    scope_incidents_query,
    scope_laboratory_query,
    scope_reagent_query,
    scope_repair_proposals_query,
    scope_reservations_query,
)
from app.services.incidents import build_incident_timeline


EXPIRY_WARNING_DAYS = 30
LIST_LIMIT = 8
CLOSED_INCIDENT_STATUSES = (IncidentStatus.RESOLVED.value, IncidentStatus.CLOSED.value)


@dataclass(frozen=True)
class EquipmentCounts:
    total: int = 0
    available: int = 0
    needs_inspection: int = 0
    out_of_service: int = 0
    under_maintenance: int = 0
    restricted: int = 0

    @property
    def unavailable(self) -> int:
        return self.out_of_service + self.under_maintenance


@dataclass(frozen=True)
class ReagentCounts:
    total: int = 0
    low_stock: int = 0
    expiring: int = 0
    expired: int = 0

    @property
    def alerts(self) -> int:
        return self.low_stock + self.expiring + self.expired


@dataclass(frozen=True)
class LaboratorySummary:
    id: int
    code: str
    name: str
    equipment: EquipmentCounts
    reagents: ReagentCounts
    open_incidents: int


@dataclass(frozen=True)
class ReagentAlert:
    reagent: Reagent
    low_stock: bool
    expired: bool
    expiring: bool
    days_to_expiry: int


@dataclass(frozen=True)
class ReporterIncident:
    id: int
    equipment_name: str
    equipment_asset_code: str
    laboratory_name: str
    severity: str
    status: str
    created_at: datetime
    last_update_at: datetime
    last_update_summary: str | None


@dataclass(frozen=True)
class AdminDashboard:
    equipment: EquipmentCounts
    reagents: ReagentCounts
    open_incidents: int
    laboratories: tuple[LaboratorySummary, ...]
    pending_proposals: tuple[RepairProposal, ...]
    pending_proposal_count: int
    critical_incidents: tuple[EquipmentIncident, ...]
    critical_incident_count: int
    kind: str = "admin"


@dataclass(frozen=True)
class LaboranDashboard:
    equipment: EquipmentCounts
    reagents: ReagentCounts
    open_incidents: int
    laboratories: tuple[LaboratorySummary, ...]
    pending_reservations: tuple[Reservation, ...]
    pending_reservation_count: int
    equipment_alerts: tuple[Equipment, ...]
    equipment_alert_count: int
    reagent_alerts: tuple[ReagentAlert, ...]
    reagent_alert_count: int
    attention_incidents: tuple[EquipmentIncident, ...]
    kind: str = "laboran"


@dataclass(frozen=True)
class MemberDashboard:
    upcoming_reservations: tuple[Reservation, ...]
    upcoming_reservation_count: int
    pending_reservations: tuple[Reservation, ...]
    pending_reservation_count: int
    incidents: tuple[ReporterIncident, ...]
    open_incident_count: int
    kind: str = "member"


Dashboard = AdminDashboard | LaboranDashboard | MemberDashboard


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _effective_severity_column():
    return func.coalesce(
        EquipmentIncident.verified_severity,
        EquipmentIncident.initial_severity,
    )


def _open_incident_clause():
    return EquipmentIncident.status.not_in(CLOSED_INCIDENT_STATUSES)


def _count(db: Session, statement) -> int:
    return int(db.scalar(select(func.count()).select_from(statement.subquery())) or 0)


def _status_sum(status: OperationalStatus):
    return func.coalesce(
        func.sum(case((Equipment.operational_status == status.value, 1), else_=0)),
        0,
    )


def _equipment_counts_by_lab(db: Session, user: User) -> dict[int, EquipmentCounts]:
    statement = scope_equipment_query(
        select(
            Equipment.laboratory_id,
            func.count(Equipment.id),
            _status_sum(OperationalStatus.AVAILABLE),
            _status_sum(OperationalStatus.NEEDS_INSPECTION),
            _status_sum(OperationalStatus.OUT_OF_SERVICE),
            _status_sum(OperationalStatus.UNDER_MAINTENANCE),
            func.coalesce(
                func.sum(case((Equipment.is_manually_restricted.is_(True), 1), else_=0)),
                0,
            ),
        ).where(Equipment.archived_at.is_(None)),
        user,
    ).group_by(Equipment.laboratory_id)
    return {
        row[0]: EquipmentCounts(*(int(value) for value in row[1:]))
        for row in db.execute(statement).all()
    }


def _reagent_counts_by_lab(
    db: Session,
    user: User,
    today: date,
) -> dict[int, ReagentCounts]:
    window_end = today + timedelta(days=EXPIRY_WARNING_DAYS)
    statement = scope_reagent_query(
        select(
            Reagent.laboratory_id,
            func.count(Reagent.id),
            func.coalesce(
                func.sum(case((Reagent.quantity <= Reagent.min_threshold, 1), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (Reagent.expiration_date.between(today, window_end), 1),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(case((Reagent.expiration_date < today, 1), else_=0)),
                0,
            ),
        ).where(Reagent.archived_at.is_(None)),
        user,
    ).group_by(Reagent.laboratory_id)
    return {
        row[0]: ReagentCounts(*(int(value) for value in row[1:]))
        for row in db.execute(statement).all()
    }


def _open_incidents_by_lab(db: Session, user: User) -> dict[int, int]:
    statement = scope_incidents_query(
        select(EquipmentIncident.laboratory_id, func.count(EquipmentIncident.id))
        .where(_open_incident_clause()),
        user,
    ).group_by(EquipmentIncident.laboratory_id)
    return {row[0]: int(row[1]) for row in db.execute(statement).all()}


def _sum_equipment(counts: list[EquipmentCounts]) -> EquipmentCounts:
    return EquipmentCounts(
        total=sum(item.total for item in counts),
        available=sum(item.available for item in counts),
        needs_inspection=sum(item.needs_inspection for item in counts),
        out_of_service=sum(item.out_of_service for item in counts),
        under_maintenance=sum(item.under_maintenance for item in counts),
        restricted=sum(item.restricted for item in counts),
    )


def _sum_reagents(counts: list[ReagentCounts]) -> ReagentCounts:
    return ReagentCounts(
        total=sum(item.total for item in counts),
        low_stock=sum(item.low_stock for item in counts),
        expiring=sum(item.expiring for item in counts),
        expired=sum(item.expired for item in counts),
    )


def _laboratory_summaries(
    db: Session,
    user: User,
    today: date,
) -> tuple[tuple[LaboratorySummary, ...], EquipmentCounts, ReagentCounts, int]:
    laboratories = db.scalars(
        scope_laboratory_query(
            select(Laboratory).order_by(Laboratory.code, Laboratory.id),
            user,
            Laboratory.id,
            catalog_view=False,
        )
    ).all()
    equipment = _equipment_counts_by_lab(db, user)
    reagents = _reagent_counts_by_lab(db, user, today)
    incidents = _open_incidents_by_lab(db, user)
    summaries = tuple(
        LaboratorySummary(
            id=lab.id,
            code=lab.code,
            name=lab.name,
            equipment=equipment.get(lab.id, EquipmentCounts()),
            reagents=reagents.get(lab.id, ReagentCounts()),
            open_incidents=incidents.get(lab.id, 0),
        )
        for lab in laboratories
    )
    return (
        summaries,
        _sum_equipment([item.equipment for item in summaries]),
        _sum_reagents([item.reagents for item in summaries]),
        sum(item.open_incidents for item in summaries),
    )


def _incident_loader_options():
    return (
        selectinload(EquipmentIncident.equipment).selectinload(Equipment.laboratory),
        selectinload(EquipmentIncident.reported_by),
    )


def _build_admin_dashboard(db: Session, user: User, today: date) -> AdminDashboard:
    laboratories, equipment, reagents, open_incidents = _laboratory_summaries(
        db, user, today
    )

    proposals_statement = scope_repair_proposals_query(
        select(RepairProposal).where(
            RepairProposal.approval_status
            == ProposalApprovalStatus.PENDING_APPROVAL.value
        ),
        user,
    )
    pending_proposals = db.scalars(
        proposals_statement.options(
            selectinload(RepairProposal.created_by),
            selectinload(RepairProposal.incident)
            .selectinload(EquipmentIncident.equipment)
            .selectinload(Equipment.laboratory),
        )
        .order_by(RepairProposal.created_at, RepairProposal.id)
        .limit(LIST_LIMIT)
    ).all()

    critical_statement = scope_incidents_query(
        select(EquipmentIncident).where(
            _open_incident_clause(),
            _effective_severity_column() == IncidentSeverity.CRITICAL.value,
        ),
        user,
    )
    critical_incidents = db.scalars(
        critical_statement.options(*_incident_loader_options())
        .order_by(EquipmentIncident.created_at.desc(), EquipmentIncident.id.desc())
        .limit(LIST_LIMIT)
    ).all()

    return AdminDashboard(
        equipment=equipment,
        reagents=reagents,
        open_incidents=open_incidents,
        laboratories=laboratories,
        pending_proposals=tuple(pending_proposals),
        pending_proposal_count=_count(db, proposals_statement),
        critical_incidents=tuple(critical_incidents),
        critical_incident_count=_count(db, critical_statement),
    )


def _reagent_alert(reagent: Reagent, today: date) -> ReagentAlert:
    days = (reagent.expiration_date - today).days
    return ReagentAlert(
        reagent=reagent,
        low_stock=reagent.quantity <= reagent.min_threshold,
        expired=days < 0,
        expiring=0 <= days <= EXPIRY_WARNING_DAYS,
        days_to_expiry=days,
    )


def _build_laboran_dashboard(db: Session, user: User, today: date) -> LaboranDashboard:
    laboratories, equipment, reagents, open_incidents = _laboratory_summaries(
        db, user, today
    )

    pending_statement = scope_reservations_query(
        select(Reservation).where(
            Reservation.status == ReservationStatus.PENDING.value
        ),
        user,
    )
    pending_reservations = db.scalars(
        pending_statement.options(
            selectinload(Reservation.user),
            selectinload(Reservation.equipment).selectinload(Equipment.laboratory),
        )
        .order_by(Reservation.start_time, Reservation.id)
        .limit(LIST_LIMIT)
    ).all()

    equipment_alert_statement = scope_equipment_query(
        select(Equipment).where(
            Equipment.archived_at.is_(None),
            (Equipment.operational_status != OperationalStatus.AVAILABLE.value)
            | Equipment.is_manually_restricted.is_(True),
        ),
        user,
    )
    severity_order = case(
        (Equipment.operational_status == OperationalStatus.OUT_OF_SERVICE.value, 0),
        (Equipment.operational_status == OperationalStatus.UNDER_MAINTENANCE.value, 1),
        (Equipment.operational_status == OperationalStatus.NEEDS_INSPECTION.value, 2),
        else_=3,
    )
    equipment_alerts = db.scalars(
        equipment_alert_statement.options(selectinload(Equipment.laboratory))
        .order_by(severity_order, Equipment.asset_code)
        .limit(LIST_LIMIT)
    ).all()

    window_end = today + timedelta(days=EXPIRY_WARNING_DAYS)
    reagent_alert_statement = scope_reagent_query(
        select(Reagent).where(
            Reagent.archived_at.is_(None),
            (Reagent.quantity <= Reagent.min_threshold)
            | (Reagent.expiration_date <= window_end),
        ),
        user,
    )
    reagent_alerts = db.scalars(
        reagent_alert_statement.options(selectinload(Reagent.laboratory))
        .order_by(Reagent.expiration_date, Reagent.id)
        .limit(LIST_LIMIT)
    ).all()

    attention_incidents = db.scalars(
        scope_incidents_query(
            select(EquipmentIncident).where(
                EquipmentIncident.status.in_(
                    (
                        IncidentStatus.REPORTED.value,
                        IncidentStatus.UNDER_ASSESSMENT.value,
                    )
                )
            ),
            user,
        )
        .options(*_incident_loader_options())
        .order_by(EquipmentIncident.created_at, EquipmentIncident.id)
        .limit(LIST_LIMIT)
    ).all()

    return LaboranDashboard(
        equipment=equipment,
        reagents=reagents,
        open_incidents=open_incidents,
        laboratories=laboratories,
        pending_reservations=tuple(pending_reservations),
        pending_reservation_count=_count(db, pending_statement),
        equipment_alerts=tuple(equipment_alerts),
        equipment_alert_count=_count(db, equipment_alert_statement),
        reagent_alerts=tuple(_reagent_alert(item, today) for item in reagent_alerts),
        reagent_alert_count=_count(db, reagent_alert_statement),
        attention_incidents=tuple(attention_incidents),
    )


def _reporter_incident(incident: EquipmentIncident) -> ReporterIncident:
    # Reporters see only the reporter-safe timeline, never internal findings.
    timeline = build_incident_timeline(list(incident.logs), internal=False)
    latest = timeline[-1] if timeline else None
    return ReporterIncident(
        id=incident.id,
        equipment_name=incident.equipment.name,
        equipment_asset_code=incident.equipment.asset_code,
        laboratory_name=incident.equipment.laboratory.name,
        severity=incident.verified_severity or incident.initial_severity,
        status=incident.status,
        created_at=incident.created_at,
        last_update_at=latest.timestamp if latest else incident.created_at,
        last_update_summary=latest.summary if latest else None,
    )


def _build_member_dashboard(db: Session, user: User, now: datetime) -> MemberDashboard:
    reservation_options = (
        selectinload(Reservation.equipment).selectinload(Equipment.laboratory),
    )
    upcoming_statement = scope_reservations_query(
        select(Reservation).where(
            Reservation.status == ReservationStatus.APPROVED.value,
            Reservation.end_time > now,
        ),
        user,
    )
    upcoming = db.scalars(
        upcoming_statement.options(*reservation_options)
        .order_by(Reservation.start_time, Reservation.id)
        .limit(LIST_LIMIT)
    ).all()

    pending_statement = scope_reservations_query(
        select(Reservation).where(
            Reservation.status == ReservationStatus.PENDING.value
        ),
        user,
    )
    pending = db.scalars(
        pending_statement.options(*reservation_options)
        .order_by(Reservation.start_time, Reservation.id)
        .limit(LIST_LIMIT)
    ).all()

    incident_statement = scope_incidents_query(select(EquipmentIncident), user)
    incidents = db.scalars(
        incident_statement.options(
            selectinload(EquipmentIncident.equipment).selectinload(Equipment.laboratory),
            selectinload(EquipmentIncident.logs),
        )
        .order_by(EquipmentIncident.created_at.desc(), EquipmentIncident.id.desc())
        .limit(LIST_LIMIT)
    ).all()

    return MemberDashboard(
        upcoming_reservations=tuple(upcoming),
        upcoming_reservation_count=_count(db, upcoming_statement),
        pending_reservations=tuple(pending),
        pending_reservation_count=_count(db, pending_statement),
        incidents=tuple(_reporter_incident(item) for item in incidents),
        open_incident_count=_count(
            db, incident_statement.where(_open_incident_clause())
        ),
    )


def build_dashboard(
    db: Session,
    user: User,
    *,
    now: datetime | None = None,
    today: date | None = None,
) -> Dashboard:
    """Return the dashboard for the user's database-backed role."""
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    # Match the reagent catalog, which evaluates expiry against date.today().
    current_date = today if today is not None else date.today()
    role = get_user_role(user)
    if role is UserRole.ADMIN:
        return _build_admin_dashboard(db, user, current_date)
    if role is UserRole.LAB_ASSISTANT:
        return _build_laboran_dashboard(db, user, current_date)
    return _build_member_dashboard(db, user, current)
