from collections.abc import Callable
from enum import Enum
from typing import Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models import User, UserRole


AUTH_USER_SESSION_KEY = "user_id"


class Permission(str, Enum):
    VIEW_CATALOG = "view_catalog"
    MANAGE_INVENTORY = "manage_inventory"
    CREATE_RESERVATION = "create_reservation"
    VIEW_RESERVATIONS = "view_reservations"
    REVIEW_RESERVATIONS = "review_reservations"
    CANCEL_OWN_RESERVATION = "cancel_own_reservation"
    REPORT_INCIDENT = "report_incident"
    VIEW_INCIDENTS = "view_incidents"
    ASSESS_INCIDENTS = "assess_incidents"
    VIEW_REPAIR_PROPOSALS = "view_repair_proposals"
    CREATE_REPAIR_PROPOSAL = "create_repair_proposal"
    APPROVE_REPAIR_PROPOSALS = "approve_repair_proposals"
    MANAGE_USERS = "manage_users"
    RESET_DEMO = "reset_demo"


ROLE_PERMISSIONS: dict[UserRole, frozenset[Permission]] = {
    UserRole.ADMIN: frozenset(
        {
            Permission.VIEW_CATALOG,
            Permission.MANAGE_INVENTORY,
            Permission.CREATE_RESERVATION,
            Permission.VIEW_RESERVATIONS,
            Permission.CANCEL_OWN_RESERVATION,
            Permission.REPORT_INCIDENT,
            Permission.VIEW_INCIDENTS,
            Permission.VIEW_REPAIR_PROPOSALS,
            Permission.APPROVE_REPAIR_PROPOSALS,
            Permission.MANAGE_USERS,
            Permission.RESET_DEMO,
        }
    ),
    UserRole.LAB_ASSISTANT: frozenset(
        {
            Permission.VIEW_CATALOG,
            Permission.MANAGE_INVENTORY,
            Permission.CREATE_RESERVATION,
            Permission.VIEW_RESERVATIONS,
            Permission.REVIEW_RESERVATIONS,
            Permission.CANCEL_OWN_RESERVATION,
            Permission.REPORT_INCIDENT,
            Permission.VIEW_INCIDENTS,
            Permission.ASSESS_INCIDENTS,
            Permission.VIEW_REPAIR_PROPOSALS,
            Permission.CREATE_REPAIR_PROPOSAL,
        }
    ),
    UserRole.STUDENT: frozenset(
        {
            Permission.VIEW_CATALOG,
            Permission.CREATE_RESERVATION,
            Permission.VIEW_RESERVATIONS,
            Permission.CANCEL_OWN_RESERVATION,
            Permission.REPORT_INCIDENT,
            Permission.VIEW_INCIDENTS,
        }
    ),
    UserRole.RESEARCHER: frozenset(
        {
            Permission.VIEW_CATALOG,
            Permission.CREATE_RESERVATION,
            Permission.VIEW_RESERVATIONS,
            Permission.CANCEL_OWN_RESERVATION,
            Permission.REPORT_INCIDENT,
            Permission.VIEW_INCIDENTS,
        }
    ),
}


def get_user_role(user: User) -> UserRole:
    """Return a validated role from the current database user record."""
    try:
        return UserRole(user.role)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="Invalid user identity.") from exc


async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """Resolve the session identity against the database for this request."""
    user_id: Any = request.session.get(AUTH_USER_SESSION_KEY)
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise HTTPException(status_code=401, detail="Authentication required.")

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required.")

    get_user_role(user)
    return user


def has_user_permission(user: User, permission: Permission) -> bool:
    """Return whether an already resolved user has one centrally defined permission."""
    return permission in ROLE_PERMISSIONS[get_user_role(user)]


def require_user_permission(user: User, permission: Permission) -> User:
    """Require one centrally defined permission for an already resolved user."""
    role = get_user_role(user)
    if permission not in ROLE_PERMISSIONS[role]:
        raise HTTPException(status_code=403, detail="Permission denied.")
    return user


def require_permission(permission: Permission) -> Callable[..., Any]:
    """Build a dependency that requires one centrally defined permission."""
    async def permission_dependency(
        current_user: User = Depends(get_current_user),
    ) -> User:
        return require_user_permission(current_user, permission)

    return permission_dependency
