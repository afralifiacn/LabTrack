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
from app.models import (
    Equipment,
    EquipmentCondition,
    Laboratory,
    OperationalStatus,
    User,
)
from app.services.authorization import (
    get_scoped_equipment,
    scope_equipment_query,
    scope_laboratory_query,
)
from app.services.incidents import (
    build_incident_view,
    is_internal_incident_viewer,
    list_visible_incidents,
)
from app.services.inventory import (
    archive_equipment,
    create_equipment,
    update_equipment,
)


class ArchiveStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    ALL = "all"


router = APIRouter(prefix="/equipment", tags=["Equipment"])

_EDITABLE_FORM_FIELDS = (
    "asset_code",
    "name",
    "brand_model",
    "storage_location",
    "condition",
    "operational_status",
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


def _create_form_values(form: Any | None = None) -> dict[str, str]:
    values = {
        "laboratory_id": "",
        "asset_code": "",
        "name": "",
        "brand_model": "",
        "storage_location": "",
        "condition": EquipmentCondition.GOOD.value,
        "operational_status": OperationalStatus.AVAILABLE.value,
    }
    if form is not None:
        for key in values:
            values[key] = _form_text(form, key)
    return values


def _equipment_form_values(equipment: Equipment) -> dict[str, str]:
    return {
        "asset_code": equipment.asset_code,
        "name": equipment.name,
        "brand_model": equipment.brand_model or "",
        "storage_location": equipment.storage_location,
        "condition": equipment.condition,
        "operational_status": equipment.operational_status,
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
    equipment: Equipment | None,
    form_values: dict[str, str],
    laboratories: list[Laboratory] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="equipment/form.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "equipment": equipment,
            "form": form_values,
            "laboratories": laboratories or [],
            "conditions": list(EquipmentCondition),
            "operational_statuses": list(OperationalStatus),
            "csrf_token": get_or_create_csrf_token(request.session),
            "error": error,
            "is_edit": equipment is not None,
        },
        status_code=status_code,
    )


@router.get("", response_class=HTMLResponse)
async def equipment_catalog(
    request: Request,
    search: str | None = Query(default=None, max_length=100),
    laboratory_id: OptionalPositiveIntQuery = None,
    operational_status: Annotated[
        OperationalStatus | None,
        BlankQueryAsNone,
    ] = None,
    condition: Annotated[EquipmentCondition | None, BlankQueryAsNone] = None,
    archive_status: Annotated[ArchiveStatus | None, BlankQueryAsNone] = None,
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    archive_status = archive_status or ArchiveStatus.ACTIVE
    can_view_archived = has_user_permission(
        current_user,
        Permission.MANAGE_INVENTORY,
    )
    if not can_view_archived:
        archive_status = ArchiveStatus.ACTIVE

    statement = scope_equipment_query(
        select(Equipment).options(selectinload(Equipment.laboratory)),
        current_user,
    )

    if archive_status is ArchiveStatus.ACTIVE:
        statement = statement.where(Equipment.archived_at.is_(None))
    elif archive_status is ArchiveStatus.ARCHIVED:
        statement = statement.where(Equipment.archived_at.is_not(None))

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
                Equipment.name.ilike(search_pattern, escape="\\"),
                Equipment.asset_code.ilike(search_pattern, escape="\\"),
            )
        )
    if laboratory_id is not None:
        statement = statement.where(Equipment.laboratory_id == laboratory_id)
    if operational_status is not None:
        statement = statement.where(
            Equipment.operational_status == operational_status.value
        )
    if condition is not None:
        statement = statement.where(Equipment.condition == condition.value)

    equipment = db.scalars(
        statement.order_by(Equipment.name, Equipment.asset_code)
    ).all()
    laboratories = db.scalars(
        scope_laboratory_query(
            select(Laboratory).order_by(Laboratory.name),
            current_user,
            Laboratory.id,
        )
    ).all()
    settings = request.app.state.settings

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="equipment/index.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "equipment": equipment,
            "laboratories": laboratories,
            "search": search or "",
            "selected_laboratory_id": laboratory_id,
            "selected_operational_status": operational_status.value
            if operational_status
            else "",
            "selected_condition": condition.value if condition else "",
            "operational_statuses": list(OperationalStatus),
            "conditions": list(EquipmentCondition),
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
                or operational_status is not None
                or condition is not None
                or (
                    can_view_archived
                    and archive_status is not ArchiveStatus.ACTIVE
                )
            ),
        },
    )


@router.get("/new", response_class=HTMLResponse)
async def equipment_new(
    request: Request,
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    return _render_form(
        request,
        equipment=None,
        form_values=_create_form_values(),
        laboratories=_management_laboratories(db, current_user),
    )


@router.post("", response_class=HTMLResponse, response_model=None)
async def equipment_create(
    request: Request,
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    form_values = _create_form_values(form)
    try:
        equipment = create_equipment(
            db,
            current_user,
            laboratory_id=_laboratory_id_from_form(form),
            asset_code=form_values["asset_code"],
            name=form_values["name"],
            brand_model=form_values["brand_model"] or None,
            storage_location=form_values["storage_location"],
            condition=form_values["condition"],
            operational_status=form_values["operational_status"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_form(
                request,
                equipment=None,
                form_values=form_values,
                laboratories=_management_laboratories(db, current_user),
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Equipment {equipment.asset_code} was created.",
        "success",
    )
    return RedirectResponse(f"/equipment/{equipment.id}", status_code=303)


@router.get("/{equipment_id}/edit", response_class=HTMLResponse)
async def equipment_edit_form(
    request: Request,
    equipment_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.MANAGE_INVENTORY)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    equipment = get_scoped_equipment(db, current_user, equipment_id)
    if equipment.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")
    return _render_form(
        request,
        equipment=equipment,
        form_values=_equipment_form_values(equipment),
    )


@router.post("/{equipment_id}/edit", response_class=HTMLResponse, response_model=None)
async def equipment_update(
    request: Request,
    equipment_id: int = Path(ge=1),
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
        equipment = update_equipment(
            db,
            current_user,
            equipment_id,
            asset_code=form_values["asset_code"],
            name=form_values["name"],
            brand_model=form_values["brand_model"] or None,
            storage_location=form_values["storage_location"],
            condition=form_values["condition"],
            operational_status=form_values["operational_status"],
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            equipment = get_scoped_equipment(db, current_user, equipment_id)
            if equipment.archived_at is not None:
                raise
            return _render_form(
                request,
                equipment=equipment,
                form_values=form_values,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        f"Equipment {equipment.asset_code} was updated.",
        "success",
    )
    return RedirectResponse(f"/equipment/{equipment.id}", status_code=303)


@router.post("/{equipment_id}/archive", response_class=HTMLResponse)
async def equipment_archive(
    request: Request,
    equipment_id: int = Path(ge=1),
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

    equipment = archive_equipment(db, current_user, equipment_id)
    add_flash(
        request.session,
        f"Equipment {equipment.asset_code} was archived.",
        "success",
    )
    return RedirectResponse("/equipment", status_code=303)


@router.get("/{equipment_id}", response_class=HTMLResponse)
async def equipment_detail(
    request: Request,
    equipment_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    equipment = get_scoped_equipment(db, current_user, equipment_id)
    settings = request.app.state.settings
    can_manage = has_user_permission(
        current_user,
        Permission.MANAGE_INVENTORY,
    )
    internal_incidents = is_internal_incident_viewer(current_user)
    incident_history = (
        [
            build_incident_view(incident, internal=internal_incidents)
            for incident in list_visible_incidents(
                db,
                current_user,
                equipment_id=equipment.id,
            )
        ]
        if has_user_permission(current_user, Permission.VIEW_INCIDENTS)
        else []
    )
    can_report_incident = (
        equipment.archived_at is None
        and has_user_permission(current_user, Permission.REPORT_INCIDENT)
    )

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="equipment/detail.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "equipment": equipment,
            "can_manage": can_manage,
            "incident_history": incident_history,
            "incident_history_is_internal": internal_incidents,
            "can_report_incident": can_report_incident,
            "csrf_token": get_or_create_csrf_token(request.session)
            if can_manage
            else None,
        },
    )
