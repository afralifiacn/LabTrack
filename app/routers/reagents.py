from datetime import date, timedelta
from enum import Enum

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.authorization import (
    Permission,
    has_user_permission,
    require_permission,
)
from app.core.database import get_db
from app.models import Laboratory, Reagent, ReagentUnit, User
from app.services.authorization import (
    get_scoped_reagent,
    scope_laboratory_query,
    scope_reagent_query,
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


@router.get("", response_class=HTMLResponse)
async def reagent_catalog(
    request: Request,
    search: str | None = Query(default=None, max_length=100),
    laboratory_id: int | None = Query(default=None, ge=1),
    unit: ReagentUnit | None = None,
    stock_status: StockStatus | None = None,
    expiry_status: ExpiryStatus | None = None,
    sort: ReagentSort = ReagentSort.EXPIRY,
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


@router.get("/{reagent_id}", response_class=HTMLResponse)
async def reagent_detail(
    request: Request,
    reagent_id: int = Path(ge=1),
    current_user: User = Depends(require_permission(Permission.VIEW_CATALOG)),
    db: Session = Depends(get_db),
) -> HTMLResponse:
    reagent = get_scoped_reagent(db, current_user, reagent_id)
    settings = request.app.state.settings

    return request.app.state.templates.TemplateResponse(
        request=request,
        name="reagents/detail.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "reagent": reagent,
        },
    )