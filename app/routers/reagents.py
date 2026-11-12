from datetime import date, timedelta
from enum import Enum
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select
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
from app.models import Laboratory, Reagent, ReagentUnit, User
from app.services.authorization import (
    get_scoped_reagent,
    scope_laboratory_query,
    scope_reagent_query,
)
from app.services.inventory import (
    archive_reagent,
    create_reagent,
    update_reagent,
)


class StockStatus(str, Enum):
    LOW = "low"
    SUFFICIENT = "sufficient"


class ExpiryStatus(str, Enum):
    EXPIRED = "expired"
    APPROACHING = "approaching"
    VALID = "valid"


class ReagentSort(str, Enum):
    EXPIRY = "expiry"
    NAME = "name"


class ArchiveStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    ALL = "all"


router = APIRouter(prefix="/reagents", tags=["Reagents"])

_EDITABLE_FORM_FIELDS = (
    "name",
    "batch_number",
    "quantity",
    "unit",
    "min_threshold",
    "storage_location",
    "expiration_date",
)


def _form_text(form: Any, key: str) -> str:
    value = form.get(key)
    return value if isinstance(value, str) else ""


def _laboratory_id_from_form(form: Any) -> object:
    """Pass valid integers to the service; let it reject every other value."""
    raw_value = form.get("laboratory_id")
    if not isinstance(raw_value, str):
        return raw_value
    try:
        return int(raw_value)
    except ValueError:
        return raw_value


def _number_from_form(form: Any, key: str) -> object:
    """Convert numeric form text; let the service reject every other value."""
    raw_value = form.get(key)
    if not isinstance(raw_value, str):
        return raw_value
    try:
        return float(raw_value)
    except (OverflowError, ValueError):
        return raw_value


def _date_from_form(form: Any, key: str) -> object:
    """Parse ISO date form text; let the service reject every other value."""
    raw_value = form.get(key)
    if not isinstance(raw_value, str):
        return raw_value
    try:
        return date.fromisoformat(raw_value.strip())
    except ValueError:
        return raw_value


def _create_form_values(form: Any | None = None) -> dict[str, str]:
    values = {
        "laboratory_id": "",
        "name": "",
        "batch_number": "",
        "quantity": "",
        "unit": ReagentUnit.ML.value,
        "min_threshold": "",
        "storage_location": "",
        "expiration_date": "",
    }
    if form is not None:
        for key in values:
            values[key] = _form_text(form, key)
    return values


def _reagent_form_values(reagent: Reagent) -> dict[str, str]:
    return {
        "name": reagent.name,
        "batch_number": reagent.batch_number,
        "quantity": str(reagent.quantity),
        "unit": reagent.unit,
        "min_threshold": str(reagent.min_threshold),
        "storage_location": reagent.storage_location,
        "expiration_date": reagent.expiration_date.isoformat(),
    }


def _management_laboratories(
    db: Session,
    current_user: User,
) -> list[Laboratory]:
    return list(
        db.scalars(
            scope_laboratory_query(
                select(Laboratory).order_by(Laboratory.name),
                current_user,
                Laboratory.id,
                catalog_view=False,
            )
        ).all()
    )


def _render_form(
    request: Request,
    *,
    reagent: Reagent | None,
    form_values: dict[str, str],
    laboratories: list[Laboratory] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reagents/form.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "reagent": reagent,
            "form": form_values,
            "laboratories": laboratories or [],
            "units": list(ReagentUnit),
            "csrf_token": get_or_create_csrf_token(request.session),
            "error": error,
            "is_edit": reagent is not None,
        },
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def reagent_catalog(
    request: Request,
    search: str | None = Query(default=None, max_length=100),
    laboratory_id: OptionalPositiveIntQuery = None,
    unit: Annotated[ReagentUnit | None, BlankQueryAsNone] = None,
    stock_status: Annotated[StockStatus | None, BlankQueryAsNone] = None,
    expiry_status: Annotated[ExpiryStatus | None, BlankQueryAsNone] = None,
    sort: Annotated[ReagentSort | None, BlankQueryAsNone] = None,
    archive_status: Annotated[ArchiveStatus | None, BlankQueryAsNone] = None,
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    sort = sort or ReagentSort.EXPIRY
    archive_status = archive_status or ArchiveStatus.ACTIVE
    can_view_archived = has_user_permission(
        current_user,
        Permission.MANAGE_INVENTORY,
    )
    if not can_view_archived:
        archive_status = ArchiveStatus.ACTIVE

    statement = scope_reagent_query(
        select(Reagent).options(selectinload(Reagent.laboratory)),
        current_user,
    )

    if archive_status is ArchiveStatus.ACTIVE:
        statement = statement.where(Reagent.archived_at.is_(None))
    elif archive_status is ArchiveStatus.ARCHIVED:
        statement = statement.where(Reagent.archived_at.is_not(None))

    search_term = search.strip() if search else ""
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        statement = statement.where(
            or_(
                Reagent.name.ilike(search_pattern, escape="\\"),
                Reagent.batch_number.ilike(search_pattern, escape="\\"),
            )
        )
    if laboratory_id is not None:
        statement = statement.where(Reagent.laboratory_id == laboratory_id)
    if unit is not None:
        statement = statement.where(Reagent.unit == unit.value)
    if stock_status is StockStatus.LOW:
        statement = statement.where(Reagent.quantity <= Reagent.min_threshold)
    elif stock_status is StockStatus.SUFFICIENT:
        statement = statement.where(Reagent.quantity > Reagent.min_threshold)

    today = date.today()
    expiry_window_end = today + timedelta(days=30)
    if expiry_status is ExpiryStatus.EXPIRED:
        statement = statement.where(Reagent.expiration_date < today)
    elif expiry_status is ExpiryStatus.APPROACHING:
        statement = statement.where(
            Reagent.expiration_date.between(today, expiry_window_end)
        )
    elif expiry_status is ExpiryStatus.VALID:
        statement = statement.where(Reagent.expiration_date > expiry_window_end)

    if sort is ReagentSort.NAME:
        statement = statement.order_by(
            Reagent.name,
            Reagent.batch_number,
            Reagent.expiration_date,
            Reagent.id,
        )
    else:
        statement = statement.order_by(
            Reagent.expiration_date,
            Reagent.name,
            Reagent.batch_number,
            Reagent.id,
        )

    reagents = db.scalars(statement).all()
    laboratories = db.scalars(
        scope_laboratory_query(
            select(Laboratory).order_by(Laboratory.name),
            current_user,
            Laboratory.id,
        )
    ).all()
    settings = request.app.state.settings
    stock_statuses = (
        (StockStatus.LOW.value, "Low stock"),
        (StockStatus.SUFFICIENT.value, "Above minimum threshold"),
    )
    expiry_statuses = (
        (ExpiryStatus.EXPIRED.value, "Expired"),
        (ExpiryStatus.APPROACHING.value, "Approaching expiry (within 30 days)"),
        (ExpiryStatus.VALID.value, "Valid (more than 30 days)"),
    )

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reagents/index.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "reagents": reagents,
            "laboratories": laboratories,
            "units": list(ReagentUnit),
            "stock_statuses": stock_statuses,
            "expiry_statuses": expiry_statuses,
            "sort_options": (
                (ReagentSort.EXPIRY.value, "Expiration date"),
                (ReagentSort.NAME.value, "Name"),
            ),
            "search": search_term,
            "selected_laboratory_id": laboratory_id,
            "selected_unit": unit.value if unit else "",
            "selected_stock_status": stock_status.value if stock_status else "",
            "selected_expiry_status": expiry_status.value if expiry_status else "",
            "selected_sort": sort.value,
            "can_view_archived": can_view_archived,
            "can_manage": can_view_archived,
            "csrf_token": get_or_create_csrf_token(request.session)
            if can_view_archived
            else None,
            "archive_statuses": (
                (ArchiveStatus.ACTIVE.value, "Active"),
                (ArchiveStatus.ARCHIVED.value, "Archived"),
                (ArchiveStatus.ALL.value, "All records"),
            ),
            "selected_archive_status": archive_status.value,
            "has_filters": bool(
                search_term
                or laboratory_id is not None
                or unit is not None
                or stock_status is not None
                or expiry_status is not None
                or sort is not ReagentSort.EXPIRY
                or (
                    can_view_archived
                    and archive_status is not ArchiveStatus.ACTIVE
                )
            ),
        },
    )


@router.get("/new", response_class=HTMLResponse)
async def reagent_new(
    request: Request,
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_form(
        request,
        reagent=None,
        form_values=_create_form_values(),
        laboratories=_management_laboratories(db, current_user),
    )


@router.post("", response_class=HTMLResponse, response_model=None)
async def reagent_create(
    request: Request,
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    form_values = _create_form_values(form)
    try:
        reagent = create_reagent(
            db,
            current_user,
            laboratory_id=_laboratory_id_from_form(form),
            name=form_values["name"],
            batch_number=form_values["batch_number"],
            quantity=_number_from_form(form, "quantity"),
            unit=form_values["unit"],
            min_threshold=_number_from_form(form, "min_threshold"),
            storage_location=form_values["storage_location"],
            expiration_date=_date_from_form(form, "expiration_date"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_form(
                request,
                reagent=None,
                form_values=form_values,
                laboratories=_management_laboratories(db, current_user),
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Reagent {reagent.name} (batch {reagent.batch_number}) was created.",
        "success",
    )
    return RedirectResponse(f"/reagents/{reagent.id}", status_code=303)


@router.get("/{reagent_id}/edit", response_class=HTMLResponse)
async def reagent_edit_form(
    request: Request,
    reagent_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    reagent = get_scoped_reagent(db, current_user, reagent_id)
    if reagent.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")
    return _render_form(
        request,
        reagent=reagent,
        form_values=_reagent_form_values(reagent),
    )


@router.post("/{reagent_id}/edit", response_class=HTMLResponse, response_model=None)
async def reagent_update(
    request: Request,
    reagent_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    form_values = {
        field: _form_text(form, field) for field in _EDITABLE_FORM_FIELDS
    }
    try:
        reagent = update_reagent(
            db,
            current_user,
            reagent_id,
            name=form_values["name"],
            batch_number=form_values["batch_number"],
            quantity=_number_from_form(form, "quantity"),
            unit=form_values["unit"],
            min_threshold=_number_from_form(form, "min_threshold"),
            storage_location=form_values["storage_location"],
            expiration_date=_date_from_form(form, "expiration_date"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            reagent = get_scoped_reagent(db, current_user, reagent_id)
            if reagent.archived_at is not None:
                raise
            return _render_form(
                request,
                reagent=reagent,
                form_values=form_values,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Reagent {reagent.name} (batch {reagent.batch_number}) was updated.",
        "success",
    )
    return RedirectResponse(f"/reagents/{reagent.id}", status_code=303)


@router.post("/{reagent_id}/archive", response_class=HTMLResponse)
async def reagent_archive(
    request: Request,
    reagent_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")
    if form.get("confirm_archive") != "yes":
        raise HTTPException(
            status_code=422,
            detail="Archive confirmation is required.",
        )

    reagent = archive_reagent(db, current_user, reagent_id)
    add_flash(
        request.session,
        f"Reagent {reagent.name} (batch {reagent.batch_number}) was archived.",
        "success",
    )
    return RedirectResponse("/reagents", status_code=303)


@router.get("/{reagent_id}", response_class=HTMLResponse)
async def reagent_detail(
    request: Request,
    reagent_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    reagent = get_scoped_reagent(db, current_user, reagent_id)
    settings = request.app.state.settings
    can_manage = has_user_permission(
        current_user,
        Permission.MANAGE_INVENTORY,
    )

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reagents/detail.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "reagent": reagent,
            "can_manage": can_manage,
            "csrf_token": get_or_create_csrf_token(request.session)
            if can_manage
            else None,
        },
    )