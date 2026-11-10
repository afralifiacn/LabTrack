import re
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import (
    get_or_create_csrf_token,
    generate_csrf_token,
    verify_password,
    validate_csrf_token,
)
from app.models import User, UserRole


router = APIRouter(tags=["Authentication"])
DEFAULT_NEXT_PATH = "/"
AUTH_USER_SESSION_KEY = "user_id"
INVALID_CREDENTIALS_MESSAGE = "Invalid email or password."
_DUMMY_PASSWORD_HASH = "$2b$12$ZleCkFEgUqefKYVLXSfTTeW8wxqwuwv.QeyeEsWw2rMMc.gKnFIcS"
_INVALID_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
DEMO_ACCOUNT_ALLOWLIST = {
    "admin": ("admin@ui.ac.id", UserRole.ADMIN.value),
    "laboran": ("laboran@ui.ac.id", UserRole.LAB_ASSISTANT.value),
    "student": ("student@ui.ac.id", UserRole.STUDENT.value),
    "researcher": ("researcher@ui.ac.id", UserRole.RESEARCHER.value),
}


def safe_next_path(value: object) -> str:
    """Return a safe local redirect path, or the public homepage."""
    if not isinstance(value, str) or not value or any(
        character.isspace() or ord(character) < 32 or ord(character) == 127
        for character in value
    ):
        return DEFAULT_NEXT_PATH
    if value.startswith("//") or "\\" in value or _INVALID_PERCENT_ESCAPE.search(value):
        return DEFAULT_NEXT_PATH

    try:
        parsed = urlsplit(value)
    except ValueError:
        return DEFAULT_NEXT_PATH

    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        return DEFAULT_NEXT_PATH

    try:
        decoded_path = unquote(parsed.path, errors="strict")
        decoded_query = unquote(parsed.query, errors="strict")
        decoded_fragment = unquote(parsed.fragment, errors="strict")
    except UnicodeDecodeError:
        return DEFAULT_NEXT_PATH
    decoded_components = (decoded_path, decoded_query, decoded_fragment)
    if (
        decoded_path.startswith("//")
        or any(segment in {".", ".."} for segment in decoded_path.split("/"))
        or any("\\" in component for component in decoded_components)
        or any(
            ord(character) < 32 or ord(character) == 127
            for component in decoded_components
            for character in component
        )
    ):
        return DEFAULT_NEXT_PATH

    return value


def _login_response(
    request: Request,
    *,
    csrf_token: str,
    next_path: str,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings = request.app.state.settings
    return request.app.state.templates.TemplateResponse(
        request=request,
        name="auth/login.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "csrf_token": csrf_token,
            "next_path": next_path,
            "error": error,
            "demo_login_enabled": settings.demo_login_permitted,
        },
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str | None = None) -> HTMLResponse:
    return _login_response(
        request,
        csrf_token=get_or_create_csrf_token(request.session),
        next_path=safe_next_path(next),
    )


@router.post("/login", response_class=HTMLResponse)
async def login(
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    next_path = safe_next_path(form.get("next"))
    submitted_email: object = form.get("email")
    password: object = form.get("password")
    email = submitted_email.strip().lower() if isinstance(submitted_email, str) else ""
    user = None
    if email and isinstance(password, str) and password:
        user = db.scalar(select(User).where(User.email == email))

    password_matches = False
    if isinstance(password, str):
        password_hash = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
        password_matches = verify_password(password, password_hash)

    if user is None or not password_matches:
        return _login_response(
            request,
            csrf_token=get_or_create_csrf_token(request.session),
            next_path=next_path,
            error=INVALID_CREDENTIALS_MESSAGE,
            status_code=401,
        )

    request.session.clear()
    request.session[AUTH_USER_SESSION_KEY] = user.id
    generate_csrf_token(request.session)
    return RedirectResponse(next_path, status_code=303)


@router.post("/demo-login")
async def demo_login(
    request: Request,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    if not request.app.state.settings.demo_login_permitted:
        raise HTTPException(status_code=404, detail="Demo login is unavailable.")

    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    account_key = form.get("account_key")
    account = (
        DEMO_ACCOUNT_ALLOWLIST.get(account_key)
        if isinstance(account_key, str)
        else None
    )
    if account is None:
        raise HTTPException(status_code=401, detail="Demo account is unavailable.")

    email, expected_role = account
    user = db.scalar(select(User).where(User.email == email))
    if user is None or user.role != expected_role:
        raise HTTPException(status_code=401, detail="Demo account is unavailable.")

    next_path = safe_next_path(form.get("next"))
    request.session.clear()
    request.session[AUTH_USER_SESSION_KEY] = user.id
    generate_csrf_token(request.session)
    return RedirectResponse(next_path, status_code=303)


@router.post("/logout")
async def logout(request: Request) -> RedirectResponse:
    form = await request.form()
    if not validate_csrf_token(request.session, form.get("csrf_token")):
        raise HTTPException(status_code=403, detail="Invalid CSRF token.")

    request.session.clear()
    generate_csrf_token(request.session)
    return RedirectResponse("/login", status_code=303)