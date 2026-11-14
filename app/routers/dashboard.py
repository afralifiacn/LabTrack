from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.authorization import AUTH_USER_SESSION_KEY, Permission, has_user_permission
from app.core.database import get_db
from app.core.navigation import ROLE_LABELS
from app.core.security import get_or_create_csrf_token
from app.models import User, UserRole
from app.services.dashboard import build_dashboard

router = APIRouter(tags=["Dashboard"])


def _optional_user(request: Request, db: Session) -> tuple[User, UserRole] | None:
    """Resolve the session identity from the database; invalid identities are anonymous."""
    user_id = request.session.get(AUTH_USER_SESSION_KEY)
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        return None
    user = db.get(User, user_id)
    if user is None:
        return None
    try:
        role = UserRole(user.role)
    except (TypeError, ValueError):
        return None
    return user, role


def _base_context(request: Request) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "project_name": settings.PROJECT_NAME,
        "project_title": settings.PROJECT_TITLE,
        "faculty_name": settings.FACULTY_NAME,
    }


def _landing_response(request: Request, signed_in: bool) -> HTMLResponse:
    context = _base_context(request)
    context["signed_in"] = signed_in
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="dashboard/index.html",
        context=context,
    )


@router.get("/", response_class=HTMLResponse)
async def landing(request: Request, db: Session = Depends(get_db)):
    """Public Home page, the main page for everyone including signed-in users."""
    return _landing_response(request, signed_in=_optional_user(request, db) is not None)


@router.get("/home")
async def legacy_home() -> RedirectResponse:
    """Keep old /home links working now that Home lives at /."""
    return RedirectResponse("/", status_code=307)


@router.get("/dashboard", response_class=HTMLResponse, response_model=None)
async def dashboard(
    request: Request, db: Session = Depends(get_db)
) -> HTMLResponse | RedirectResponse:
    """Role-tailored dashboard; anonymous visitors are sent to log in first."""
    templates = request.app.state.templates
    identity = _optional_user(request, db)
    if identity is None:
        return RedirectResponse("/login?next=/dashboard", status_code=303)

    context = _base_context(request)

    user, role = identity
    context.update(
        {
            "dashboard": build_dashboard(db, user),
            "user_name": user.name,
            "role_label": ROLE_LABELS[role],
            "can_reset_demo": has_user_permission(user, Permission.RESET_DEMO),
            "can_create_reservation": has_user_permission(
                user, Permission.CREATE_RESERVATION
            ),
            "can_report_incident": has_user_permission(user, Permission.REPORT_INCIDENT),
            "csrf_token": get_or_create_csrf_token(request.session),
        }
    )
    return templates.TemplateResponse(
        request=request,
        name="dashboard/home.html",
        context=context,
    )
