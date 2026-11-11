from enum import Enum

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import (
    Permission,
    has_user_permission,
    require_permission,
)
from app.core.database import get_db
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


class ArchiveStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    ALL = "all"


router = APIRouter(prefix="/equipment", tags=["Equipment"])


@router.get("", response_class=HTMLResponse)
async def equipment_catalog(
    request: Request,
    search: str | None = Query(default=None, max_length=100),
    laboratory_id: int | None = Query(default=None, ge=1),
    operational_status: OperationalStatus | None = None,
    condition: EquipmentCondition | None = None,
    archive_status: ArchiveStatus = ArchiveStatus.ACTIVE,
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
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


@router.get("/{equipment_id}", response_class=HTMLResponse)
async def equipment_detail(
    request: Request,
    equipment_id: int,
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    equipment = get_scoped_equipment(db, current_user, equipment_id)
    settings = request.app.state.settings

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="equipment/detail.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "equipment": equipment,
        },
    )