"""Administrator-only utilities."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.core.authorization import Permission, require_permission
from app.core.database import get_db
from app.core.flash import add_flash
from app.core.security import get_or_create_csrf_token, validate_csrf_token
from app.models import User
from app.services.demo_reset import (
    RESET_CONFIRMATION_PHRASE,
    demo_reset_unavailable_reason,
    reset_demo_data,
)


router = APIRouter(prefix="/admin", tags=["Administration"])
RESET_PATH = "/admin/reset-demo-data"


def _render_reset_page(
    request: Request,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="admin/reset_demo.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "unavailable_reason": demo_reset_unavailable_reason(
                settings,
                request.app.state.database_engine,
            ),
            "confirmation_phrase": RESET_CONFIRMATION_PHRASE,
            "csrf_token": get_or_create_csrf_token(request.session),
            "error": error,
        },
        status_code=status_code,
    )


@router.get("/reset-demo-data", response_class=HTMLResponse)
async def reset_demo_page(
    request: Request,
    current_user: User = Depends(require_permission(Permission.RESET_DEMO)),
) -> HTMLResponse:
    return _render_reset_page(request)


@router.post("/reset-demo-data", response_class=HTMLResponse, response_model=None)
async def reset_demo(
    request: Request,
    current_user: User = Depends(require_permission(Permission.RESET_DEMO)),
    db: Session = Depends(get_db),
) -> HTMLResponse | RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    try:
        result = reset_demo_data(
            db,
            current_user,
            settings=request.app.state.settings,
            engine=request.app.state.database_engine,
            confirmation=form.get("confirmation"),
        )
    except HTTPException as exc:
        if exc.status_code in (409, 422):
            return _render_reset_page(
                request,
                error=exc.detail,
                status_code=exc.status_code,
            )
        raise

    add_flash(
        request.session,
        (
            "Demo data was reset: "
            f"{result.laboratories} laboratories, {result.equipment} equipment assets, "
            f"and {result.reagents} reagent batches were restored."
        ),
        "success",
    )
    return RedirectResponse("/dashboard", status_code=303)
