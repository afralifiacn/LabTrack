"""Reservation booking, review, and cancellation routes."""

from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case, select
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import (
    Permission,
    has_user_permission,
    require_permission,
)
from app.core.database import get_db
from app.core.flash import add_flash
from app.core.query import BlankQueryAsNone, OptionalPositiveIntQuery
from app.core.security import get_or_create_csrf_token, validate_csrf_token
from app.core.timezone import format_wib_input
from app.models import (
    Equipment,
    Reservation,
    ReservationStatus,
    User,
)
from app.services.authorization import (
    get_scoped_reservation,
    scope_equipment_query,
    scope_reservations_query,
)
from app.services.reservations import (
    approve_reservation,
    cancel_reservation,
    create_reservation,
    reject_reservation,
)


router = APIRouter(prefix="/reservations", tags=["Reservations"])

_FORM_FIELDS = ("equipment_id", "start_time", "end_time", "purpose")


def _form_text(form: Any, key: str) -> str:
    value = form.get(key)
    return value if isinstance(value, str) else ""


def _equipment_id_from_form(form: Any) -> object:
    """Pass valid integers to the service; let it reject every other value."""
    raw_value = form.get("equipment_id")
    if not isinstance(raw_value, str):
        return raw_value
    try:
        return int(raw_value)
    except ValueError:
        return raw_value


def _create_form_values(form: Any | None = None) -> dict[str, str]:
    values = {field: "" for field in _FORM_FIELDS}
    if form is not None:
        for field in values:
            values[field] = _form_text(form, field)
    return values


def _eligible_equipment(db: Session, user: User) -> list[Equipment]:
    statement = scope_equipment_query(
        select(Equipment)
        .options(selectinload(Equipment.laboratory))
        .where(Equipment.archived_at.is_(None))
        .order_by(Equipment.name, Equipment.id),
        user,
    )
    return [item for item in db.scalars(statement).all() if item.is_reservable]


def _selected_equipment(
    equipment: list[Equipment],
    raw_equipment_id: object,
) -> Equipment | None:
    if not isinstance(raw_equipment_id, str) or not raw_equipment_id.strip():
        return None
    try:
        equipment_id = int(raw_equipment_id)
    except ValueError:
        return None
    return next((item for item in equipment if item.id == equipment_id), None)


def _render_form(
    request: Request,
    *,
    db: Session,
    current_user: User,
    form_values: dict[str, str],
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = request.app.state.settings
    equipment = _eligible_equipment(db, current_user)
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reservations/form.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "equipment": equipment,
            "form": form_values,
            "selected_equipment": _selected_equipment(
                equipment,
                form_values["equipment_id"],
            ),
            "min_start": format_wib_input(datetime.now(timezone.utc)),
            "csrf_token": get_or_create_csrf_token(request.session),
            "error": error,
        },
        status_code=status_code,
    )


def _detail_context(
    request: Request,
    current_user: User,
    reservation: Reservation,
    *,
    error: str | None = None,
) -> dict[str, object]:
    settings = request.app.state.settings
    can_review = has_user_permission(current_user, Permission.REVIEW_RESERVATIONS)
    pending = reservation.status == ReservationStatus.PENDING.value
    is_owner = reservation.user_id == current_user.id
    return {
        "project_name": settings.PROJECT_NAME,
        "project_title": settings.PROJECT_TITLE,
        "reservation": reservation,
        "can_approve": can_review and pending and not is_owner,
        "can_reject": can_review and pending,
        "can_cancel": is_owner and pending,
        "csrf_token": get_or_create_csrf_token(request.session),
        "error": error,
    }


def _render_detail(
    request: Request,
    current_user: User,
    reservation: Reservation,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reservations/detail.html",
        context=_detail_context(
            request,
            current_user,
            reservation,
            error=error,
        ),
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def reservations_index(
    request: Request,
    status: Annotated[ReservationStatus | None, BlankQueryAsNone] = None,
    equipment_id: OptionalPositiveIntQuery = None,
    current_user: User = Depends(require_permission(Permission.VIEW_RESERVATIONS)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    statement = scope_reservations_query(
        select(Reservation).options(
            selectinload(Reservation.equipment).selectinload(Equipment.laboratory),
            selectinload(Reservation.user),
            selectinload(Reservation.reviewed_by),
        ),
        current_user,
    )
    if status is not None:
        statement = statement.where(Reservation.status == status.value)
    if equipment_id is not None:
        statement = statement.where(Reservation.equipment_id == equipment_id)
    statement = statement.order_by(
        case(
            (Reservation.status == ReservationStatus.PENDING.value, 0),
            else_=1,
        ),
        Reservation.start_time,
        Reservation.id,
    )

    reservations = db.scalars(statement).all()
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reservations/index.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "reservations": reservations,
            "statuses": list(ReservationStatus),
            "selected_status": status.value if status else "",
            "selected_equipment_id": equipment_id,
            "can_review": has_user_permission(
                current_user,
                Permission.REVIEW_RESERVATIONS,
            ),
            "current_user_id": current_user.id,
            "csrf_token": get_or_create_csrf_token(request.session),
            "has_filters": status is not None or equipment_id is not None,
        },
    )


@router.get("/new", response_class=HTMLResponse)
async def reservation_new(
    request: Request,
    equipment_id: OptionalPositiveIntQuery = None,
    current_user: User = Depends(require_permission(Permission.CREATE_RESERVATION)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    form_values = _create_form_values()
    if equipment_id is not None:
        form_values["equipment_id"] = str(equipment_id)
    return _render_form(
        request,
        db=db,
        current_user=current_user,
        form_values=form_values,
    )


@router.post("", response_class=HTMLResponse, response_model=None)
async def reservation_create(
    request: Request,
    current_user: User = Depends(require_permission(Permission.CREATE_RESERVATION)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    form_values = _create_form_values(form)
    try:
        reservation = create_reservation(
            db,
            current_user,
            equipment_id=_equipment_id_from_form(form),
            start_time=form_values["start_time"],
            end_time=form_values["end_time"],
            purpose=form_values["purpose"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_form(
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
        f"Reservation #{reservation.id} was submitted for review.",
        "success",
    )
    return RedirectResponse(f"/reservations/{reservation.id}", status_code=303)


@router.get("/{reservation_id}", response_class=HTMLResponse)
async def reservation_detail(
    request: Request,
    reservation_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.VIEW_RESERVATIONS)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    reservation = get_scoped_reservation(db, current_user, reservation_id)
    return _render_detail(request, current_user, reservation)


@router.post("/{reservation_id}/approve", response_class=HTMLResponse, response_model=None)
async def reservation_approve(
    request: Request,
    reservation_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.REVIEW_RESERVATIONS)),
    db: Session = Depends(get_db),
) -> RedirectResponse | HTMLResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    try:
        result = approve_reservation(db, current_user, reservation_id)
    except HTTPException as exc:
        if exc.status_code == 409:
            reservation = get_scoped_reservation(db, current_user, reservation_id)
            return _render_detail(
                request,
                current_user,
                reservation,
                error=exc.detail,
                status_code=409,
            )
        raise

    message = f"Reservation #{reservation_id} was approved."
    rejected_count = len(result.auto_rejected_ids)
    if rejected_count:
        message += (
            f" {rejected_count} overlapping pending reservation"
            f"{'s were' if rejected_count != 1 else ' was'} automatically rejected."
        )
    add_flash(request.session, message, "success")
    return RedirectResponse(f"/reservations/{reservation_id}", status_code=303)


@router.post("/{reservation_id}/reject", response_class=HTMLResponse, response_model=None)
async def reservation_reject(
    request: Request,
    reservation_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.REVIEW_RESERVATIONS)),
    db: Session = Depends(get_db),
) -> RedirectResponse | HTMLResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    reason = form.get("rejection_reason")
    try:
        reject_reservation(
            db,
            current_user,
            reservation_id,
            reason=reason if isinstance(reason, str) else None,
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            reservation = get_scoped_reservation(db, current_user, reservation_id)
            return _render_detail(
                request,
                current_user,
                reservation,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Reservation #{reservation_id} was rejected.",
        "success",
    )
    return RedirectResponse(f"/reservations/{reservation_id}", status_code=303)


@router.post("/{reservation_id}/cancel", response_class=HTMLResponse, response_model=None)
async def reservation_cancel(
    request: Request,
    reservation_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.CANCEL_OWN_RESERVATION)),
    db: Session = Depends(get_db),
) -> RedirectResponse | HTMLResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    try:
        cancel_reservation(db, current_user, reservation_id)
    except HTTPException as exc:
        if exc.status_code == 409:
            reservation = get_scoped_reservation(db, current_user, reservation_id)
            return _render_detail(
                request,
                current_user,
                reservation,
                error=exc.detail,
                status_code=409,
            )
        raise

    add_flash(
        request.session,
        f"Reservation #{reservation_id} was cancelled.",
        "success",
    )
    return RedirectResponse(f"/reservations/{reservation_id}", status_code=303)
