"""Equipment incident reporting, assessment, proposal, and closure routes.

Business rules live in ``app.services.incidents``. These routes only parse
form input, enforce CSRF before any service call, and choose which data each
role may receive. Students and Researchers are only ever given
``IncidentView`` projections built with ``internal=False``.
"""

import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import (
    Permission,
    has_user_permission,
    require_permission,
)
from app.core.database import get_db
from app.core.flash import add_flash
from app.core.query import OptionalPositiveIntQuery
from app.core.security import get_or_create_csrf_token, validate_csrf_token
from app.core.timezone import format_wib_input
from app.models import (
    Equipment,
    EquipmentCondition,
    EquipmentIncident,
    FundingSource,
    IncidentSeverity,
    IncidentStatus,
    ProposalApprovalStatus,
    ResolutionType,
    ResponsibilityVerdict,
    User,
)
from app.services.authorization import scope_equipment_query
from app.services.incidents import (
    COMPLETION_FINAL_CONDITIONS,
    approve_repair_proposal,
    assess_incident,
    build_incident_view,
    complete_incident,
    create_incident,
    create_repair_proposal,
    get_visible_incident,
    has_pending_proposal,
    is_internal_incident_viewer,
    list_incident_proposals,
    list_visible_incidents,
    reject_repair_proposal,
    restore_incident_equipment,
    restrict_incident_equipment,
)


router = APIRouter(prefix="/incidents", tags=["Incidents"])

_REPORT_FIELDS = ("equipment_id", "incident_date", "initial_severity", "description")
_PROPOSAL_FIELDS = (
    "proposed_resolution_type",
    "proposed_estimated_cost",
    "proposed_funding_source",
    "proposal_notes",
)
# Plain digits with at most two decimals. Rejecting a third decimal also
# rejects Indonesian thousands notation such as "1.500" instead of
# silently reading it as 1.5.
_MONEY_PATTERN = re.compile(r"\d{1,13}(?:\.\d{1,2})?")
_MONEY_ERROR = (
    "{label} must be a nonnegative amount in rupiah using digits only, "
    "with at most two decimals and no thousands separators."
)


class _FormError(Exception):
    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _form_text(form: Any, key: str) -> str:
    value = form.get(key)
    return value if isinstance(value, str) else ""


def _optional_form_text(form: Any, key: str) -> str | None:
    value = form.get(key)
    return value if isinstance(value, str) else None


def _int_or_raw(raw_value: object) -> object:
    """Pass valid integers to the service; let it reject every other value."""
    if not isinstance(raw_value, str):
        return raw_value
    try:
        return int(raw_value)
    except ValueError:
        return raw_value


def _parse_money(raw_value: object, label: str) -> float:
    """Validate a rupiah amount from a form before it reaches a service."""
    if not isinstance(raw_value, str):
        raise _FormError(_MONEY_ERROR.format(label=label))
    cleaned = raw_value.strip()
    if not _MONEY_PATTERN.fullmatch(cleaned):
        raise _FormError(_MONEY_ERROR.format(label=label))
    try:
        amount = Decimal(cleaned)
    except InvalidOperation as exc:
        raise _FormError(_MONEY_ERROR.format(label=label)) from exc
    return float(amount)


def _require_csrf(request: Request, form: Any) -> None:
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")


def _base_context(request: Request) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "project_name": settings.PROJECT_NAME,
        "project_title": settings.PROJECT_TITLE,
        "csrf_token": get_or_create_csrf_token(request.session),
    }


# ---------------------------------------------------------------------------
# Report form
# ---------------------------------------------------------------------------


def _reportable_equipment(db: Session, user: User) -> list[Equipment]:
    statement = scope_equipment_query(
        select(Equipment)
        .options(selectinload(Equipment.laboratory))
        .where(Equipment.archived_at.is_(None))
        .order_by(Equipment.name, Equipment.id),
        user,
    )
    return list(db.scalars(statement).all())


def _report_form_values(form: Any | None = None) -> dict[str, str]:
    values = {field: "" for field in _REPORT_FIELDS}
    if form is not None:
        for field in values:
            values[field] = _form_text(form, field)
    return values


def _render_report_form(
    request: Request,
    *,
    db: Session,
    current_user: User,
    form_values: dict[str, str],
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    context = _base_context(request)
    context.update(
        {
            "equipment": _reportable_equipment(db, current_user),
            "form": form_values,
            "severities": list(IncidentSeverity),
            "max_incident_date": format_wib_input(datetime.now(timezone.utc)),
            "error": error,
        }
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="incidents/form.html",
        context=context,
        status_code=status_code,
    )


# ---------------------------------------------------------------------------
# Detail
# ---------------------------------------------------------------------------


def _detail_context(
    request: Request,
    db: Session,
    current_user: User,
    incident: EquipmentIncident,
    *,
    error: str | None = None,
    assess_form: dict[str, str] | None = None,
    complete_form: dict[str, str] | None = None,
    decision_form: dict[str, str] | None = None,
) -> dict[str, object]:
    internal = is_internal_incident_viewer(current_user)
    context = _base_context(request)
    context.update(
        {
            "summary": build_incident_view(
                incident,
                internal=internal,
                include_history=True,
            ),
            "is_internal": internal,
            "error": error,
        }
    )
    if not internal:
        # Reporter context: safe projection only. No ORM incident, proposals,
        # responsibility data, assessor identity, or action controls.
        return context

    status = incident.status
    is_open = status != IncidentStatus.CLOSED.value
    can_assess_permission = has_user_permission(
        current_user,
        Permission.ASSESS_INCIDENTS,
    )
    equipment = incident.equipment
    pending_exists = has_pending_proposal(db, incident)
    context.update(
        {
            "incident": incident,
            "equipment": equipment,
            "proposals": list_incident_proposals(db, current_user, incident),
            "can_assess": can_assess_permission
            and status
            in (
                IncidentStatus.REPORTED.value,
                IncidentStatus.UNDER_ASSESSMENT.value,
            ),
            "can_restrict": can_assess_permission
            and is_open
            and not equipment.is_manually_restricted,
            "can_restore": can_assess_permission
            and is_open
            and equipment.is_manually_restricted,
            "can_propose": has_user_permission(
                current_user,
                Permission.CREATE_REPAIR_PROPOSAL,
            )
            and status == IncidentStatus.UNDER_ASSESSMENT.value
            and not pending_exists,
            "can_decide": has_user_permission(
                current_user,
                Permission.APPROVE_REPAIR_PROPOSALS,
            ),
            "can_complete": can_assess_permission
            and status
            in (
                IncidentStatus.UNDER_ASSESSMENT.value,
                IncidentStatus.REPAIR_IN_PROGRESS.value,
            ),
            "severities": list(IncidentSeverity),
            "verdicts": [
                item
                for item in ResponsibilityVerdict
                if item is not ResponsibilityVerdict.PENDING_ASSESSMENT
            ],
            "resolution_types": list(ResolutionType),
            "funding_sources": list(FundingSource),
            "final_conditions": [
                item
                for item in EquipmentCondition
                if item.value in COMPLETION_FINAL_CONDITIONS
            ],
            "assess_form": assess_form
            or {
                "technical_findings": incident.technical_findings or "",
                "verified_severity": incident.verified_severity
                or incident.initial_severity,
                "responsibility_verdict": (
                    incident.responsibility_verdict
                    if incident.responsibility_verdict
                    != ResponsibilityVerdict.PENDING_ASSESSMENT.value
                    else ""
                ),
                "responsibility_notes": incident.responsibility_notes or "",
            },
            "complete_form": complete_form
            or {"final_condition": "", "resolution_type": "", "resolution_notes": ""},
            "decision_form": decision_form or {},
            "pending_status": ProposalApprovalStatus.PENDING_APPROVAL.value,
        }
    )
    return context


def _render_detail(
    request: Request,
    db: Session,
    current_user: User,
    incident_id: int,
    *,
    error: str | None = None,
    status_code: int = 200,
    **forms: dict[str, str] | None,
) -> HTMLResponse:
    # Reload after a failed service call: the service rolled the session back.
    incident = get_visible_incident(db, current_user, incident_id)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="incidents/detail.html",
        context=_detail_context(
            request,
            db,
            current_user,
            incident,
            error=error,
            **forms,
        ),
        status_code=status_code,
    )


def _render_proposal_form(
    request: Request,
    db: Session,
    current_user: User,
    incident_id: int,
    *,
    form_values: dict[str, str],
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    incident = get_visible_incident(db, current_user, incident_id)
    context = _base_context(request)
    context.update(
        {
            "summary": build_incident_view(incident, internal=True),
            "incident": incident,
            "form": form_values,
            "resolution_types": list(ResolutionType),
            "funding_sources": list(FundingSource),
            "error": error,
        }
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="incidents/proposals.html",
        context=context,
        status_code=status_code,
    )


def _redirect_to_incident(incident_id: int) -> RedirectResponse:
    return RedirectResponse(f"/incidents/{incident_id}", status_code=303)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
async def incidents_index(
    request: Request,
    current_user: User = Depends(require_permission(Permission.VIEW_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    internal = is_internal_incident_viewer(current_user)
    incidents = [
        build_incident_view(incident, internal=internal)
        for incident in list_visible_incidents(db, current_user)
    ]
    context = _base_context(request)
    context.update(
        {
            "incidents": incidents,
            "is_internal": internal,
            "can_report": has_user_permission(
                current_user,
                Permission.REPORT_INCIDENT,
            ),
        }
    )
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="incidents/index.html",
        context=context,
    )


@router.get("/new", response_class=HTMLResponse)
async def incident_new(
    request: Request,
    equipment: OptionalPositiveIntQuery = None,
    current_user: User = Depends(require_permission(Permission.REPORT_INCIDENT)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    # Prefill uses ``?equipment=<id>``; the select still only offers
    # equipment within the reporter's scope.
    form_values = _report_form_values()
    if equipment is not None:
        form_values["equipment_id"] = str(equipment)
    return _render_report_form(
        request,
        db=db,
        current_user=current_user,
        form_values=form_values,
    )


@router.post("", response_class=HTMLResponse, response_model=None)
async def incident_create(
    request: Request,
    current_user: User = Depends(require_permission(Permission.REPORT_INCIDENT)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    form_values = _report_form_values(form)
    try:
        incident = create_incident(
            db,
            current_user,
            equipment_id=_int_or_raw(form.get("equipment_id")),
            incident_date=form_values["incident_date"],
            initial_severity=form_values["initial_severity"],
            description=form_values["description"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_report_form(
                request,
                db=db,
                current_user=current_user,
                form_values=form_values,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Incident #{incident.id} was reported. Thank you for reporting it.",
        "success",
    )
    return _redirect_to_incident(incident.id)


@router.get("/{incident_id}", response_class=HTMLResponse)
async def incident_detail(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.VIEW_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_detail(request, db, current_user, incident_id)


@router.post("/{incident_id}/assess", response_class=HTMLResponse, response_model=None)
async def incident_assess(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.ASSESS_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    assess_form = {
        key: _form_text(form, key)
        for key in (
            "technical_findings",
            "verified_severity",
            "responsibility_verdict",
            "responsibility_notes",
        )
    }
    try:
        assess_incident(
            db,
            current_user,
            incident_id=incident_id,
            technical_findings=assess_form["technical_findings"],
            verified_severity=assess_form["verified_severity"],
            responsibility_verdict=assess_form["responsibility_verdict"],
            responsibility_notes=assess_form["responsibility_notes"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
                assess_form=assess_form,
            )
        raise

    add_flash(request.session, "Technical assessment saved.", "success")
    return _redirect_to_incident(incident_id)


@router.post("/{incident_id}/restrict", response_class=HTMLResponse, response_model=None)
async def incident_restrict(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.ASSESS_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    try:
        restrict_incident_equipment(
            db,
            current_user,
            incident_id=incident_id,
            reason=_form_text(form, "reason"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(request.session, "Equipment was manually restricted.", "success")
    return _redirect_to_incident(incident_id)


@router.post("/{incident_id}/restore", response_class=HTMLResponse, response_model=None)
async def incident_restore(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.ASSESS_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    try:
        restore_incident_equipment(
            db,
            current_user,
            incident_id=incident_id,
            note=_optional_form_text(form, "note"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(request.session, "Manual restriction was cleared.", "success")
    return _redirect_to_incident(incident_id)


@router.get("/{incident_id}/proposals/new", response_class=HTMLResponse)
async def proposal_new(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(
        require_permission(Permission.CREATE_REPAIR_PROPOSAL)
    ),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_proposal_form(
        request,
        db,
        current_user,
        incident_id,
        form_values={field: "" for field in _PROPOSAL_FIELDS},
    )


@router.post("/{incident_id}/proposals", response_class=HTMLResponse, response_model=None)
async def proposal_create(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(
        require_permission(Permission.CREATE_REPAIR_PROPOSAL)
    ),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    form_values = {field: _form_text(form, field) for field in _PROPOSAL_FIELDS}
    try:
        estimated_cost = _parse_money(
            form.get("proposed_estimated_cost"),
            "Estimated cost",
        )
    except _FormError as exc:
        return _render_proposal_form(
            request,
            db,
            current_user,
            incident_id,
            form_values=form_values,
            error=exc.detail,
            status_code=422,
        )

    try:
        create_repair_proposal(
            db,
            current_user,
            incident_id=incident_id,
            proposed_resolution_type=form_values["proposed_resolution_type"],
            proposal_notes=form_values["proposal_notes"],
            proposed_estimated_cost=estimated_cost,
            proposed_funding_source=form_values["proposed_funding_source"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_proposal_form(
                request,
                db,
                current_user,
                incident_id,
                form_values=form_values,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        "Proposal submitted for administrative review.",
        "success",
    )
    return _redirect_to_incident(incident_id)


@router.post(
    "/{incident_id}/proposals/{proposal_id}/approve",
    response_class=HTMLResponse,
    response_model=None,
)
async def proposal_approve(
    request: Request,
    incident_id: int = Path(ge=1),
    proposal_id: int = Path(ge=1),
    current_user: User = Depends(
        require_permission(Permission.APPROVE_REPAIR_PROPOSALS)
    ),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    decision_form = {
        "proposal_id": str(proposal_id),
        "final_approved_cost": _form_text(form, "final_approved_cost"),
        "final_funding_source": _form_text(form, "final_funding_source"),
        "admin_notes": _form_text(form, "admin_notes"),
    }
    try:
        final_cost = _parse_money(
            form.get("final_approved_cost"),
            "Final approved cost",
        )
    except _FormError as exc:
        return _render_detail(
            request,
            db,
            current_user,
            incident_id,
            error=exc.detail,
            status_code=422,
            decision_form=decision_form,
        )

    try:
        approve_repair_proposal(
            db,
            current_user,
            incident_id=incident_id,
            proposal_id=proposal_id,
            final_approved_cost=final_cost,
            final_funding_source=decision_form["final_funding_source"],
            admin_notes=decision_form["admin_notes"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
                decision_form=decision_form,
            )
        raise

    add_flash(request.session, "Proposal approved. Repair is in progress.", "success")
    return _redirect_to_incident(incident_id)


@router.post(
    "/{incident_id}/proposals/{proposal_id}/reject",
    response_class=HTMLResponse,
    response_model=None,
)
async def proposal_reject(
    request: Request,
    incident_id: int = Path(ge=1),
    proposal_id: int = Path(ge=1),
    current_user: User = Depends(
        require_permission(Permission.APPROVE_REPAIR_PROPOSALS)
    ),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    try:
        reject_repair_proposal(
            db,
            current_user,
            incident_id=incident_id,
            proposal_id=proposal_id,
            rejection_reason=_form_text(form, "rejection_reason"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        "Proposal rejected. The incident returned to assessment.",
        "success",
    )
    return _redirect_to_incident(incident_id)


@router.post("/{incident_id}/complete", response_class=HTMLResponse, response_model=None)
async def incident_complete(
    request: Request,
    incident_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.ASSESS_INCIDENTS)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    _require_csrf(request, form)

    complete_form = {
        key: _form_text(form, key)
        for key in ("final_condition", "resolution_type", "resolution_notes")
    }
    raw_resolution_type = complete_form["resolution_type"].strip()
    try:
        complete_incident(
            db,
            current_user,
            incident_id=incident_id,
            final_condition=complete_form["final_condition"],
            resolution_notes=complete_form["resolution_notes"],
            # Blank keeps the approved service default (approved proposal
            # type, otherwise internal repair).
            resolution_type=raw_resolution_type or None,
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_detail(
                request,
                db,
                current_user,
                incident_id,
                error=exc.detail,
                status_code=exc.status_code,
                complete_form=complete_form,
            )
        raise

    add_flash(request.session, f"Incident #{incident_id} was closed.", "success")
    return _redirect_to_incident(incident_id)
