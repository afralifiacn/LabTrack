"""Database-backed navigation identity for shared templates."""

from dataclasses import dataclass

from fastapi import Request

from app.core.authorization import AUTH_USER_SESSION_KEY
from app.core.security import get_or_create_csrf_token
from app.models import User, UserRole


ROLE_LABELS: dict[UserRole, str] = {
    UserRole.ADMIN: "Admin",
    UserRole.LAB_ASSISTANT: "Laboran",
    UserRole.STUDENT: "Student",
    UserRole.RESEARCHER: "Researcher",
}


@dataclass(frozen=True)
class NavigationUser:
    """Safe display data for the authenticated navigation identity."""

    name: str
    role_label: str


def _valid_user_id(value: object) -> int | None:
    """Accept only positive integer session IDs; reject booleans and strings."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def build_navigation_context(request: Request) -> dict[str, object]:
    """Resolve navigation identity from the database, never from session claims."""
    user_id = _valid_user_id(request.session.get(AUTH_USER_SESSION_KEY))
    if user_id is None:
        return {"nav_user": None, "nav_csrf_token": None}

    with request.app.state.session_factory() as db:
        user = db.get(User, user_id)
        if user is None:
            return {"nav_user": None, "nav_csrf_token": None}
        try:
            role = UserRole(user.role)
        except (TypeError, ValueError):
            return {"nav_user": None, "nav_csrf_token": None}
        name = user.name

    return {
        "nav_user": NavigationUser(
            name=name,
            role_label=ROLE_LABELS[role],
        ),
        "nav_csrf_token": get_or_create_csrf_token(request.session),
    }
