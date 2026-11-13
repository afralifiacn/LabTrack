"""Admin-only reset of disposable demonstration data back to the seed state.

The reset is refused unless every safety gate passes:

* ``DEMO_RESET_ENABLED`` is set and ``ENVIRONMENT`` is ``development`` or ``demo``;
* the bound database is SQLite and is not the protected ``labtrack.db`` file;
* all four seeded demo accounts exist with their expected roles.

The four demo accounts keep their IDs and password hashes so the acting
Administrator stays signed in and no plaintext password is needed. Every
other record is deleted and the seeded laboratories, assignments, equipment,
and reagent batches are inserted again inside one ``BEGIN IMMEDIATE``
transaction; any failure rolls the whole reset back.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import delete, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.authorization import Permission, require_user_permission
from app.core.config import Settings
from app.core.database import Base
from app.models import User
import seed_data


RESET_CONFIRMATION_PHRASE = "RESET"
LOCK_BUSY_MESSAGE = "The database is busy. Please retry the demo reset."
_DEMO_USERS = {values["email"]: values for values in seed_data.USER_DATA}


@dataclass(frozen=True)
class DemoResetResult:
    laboratories: int
    equipment: int
    reagents: int


def demo_reset_unavailable_reason(settings: Settings, engine: Engine) -> str | None:
    """Return why a reset is refused for this app, or ``None`` when allowed."""
    if not settings.DEMO_RESET_ENABLED:
        return "Demo reset is disabled. Set DEMO_RESET_ENABLED=true to allow it."
    if not settings.demo_environment:
        return "Demo reset is only available in the development or demo environment."
    if engine.dialect.name != "sqlite":
        return "Demo reset supports SQLite demo databases only."
    database_path = engine.url.database
    if not database_path:
        return "Demo reset requires an explicit SQLite demo database."
    try:
        seed_data._assert_safe_database_path(database_path)
    except seed_data.SeedError:
        return (
            "Demo reset refuses the protected labtrack.db database. "
            "Point DATABASE_URL at a disposable demo database."
        )
    return None


def _validate_demo_accounts(db: Session) -> list[User]:
    users = db.scalars(select(User).where(User.email.in_(_DEMO_USERS))).all()
    by_email = {user.email: user for user in users}
    for email, values in _DEMO_USERS.items():
        user = by_email.get(email)
        if user is None or user.role != values["role"].value:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Demo reset requires the four seeded demo accounts. "
                    "Re-create the demo database with seed_data.py."
                ),
            )
    return users


def _drop_triggers(db: Session) -> list[str]:
    """Drop and return the CREATE statements of triggers that block deletion."""
    rows = db.execute(
        text(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'trigger' AND name NOT LIKE 'sqlite_%'"
        )
    ).all()
    for name, _sql in rows:
        quoted = name.replace('"', '""')
        db.execute(text(f'DROP TRIGGER "{quoted}"'))
    return [sql for _name, sql in rows if sql]


def _clear_records(db: Session) -> None:
    demo_emails = tuple(_DEMO_USERS)
    for table in reversed(Base.metadata.sorted_tables):
        if table.name == User.__tablename__:
            db.execute(delete(table).where(table.c.email.not_in(demo_emails)))
        else:
            db.execute(delete(table))


def _restore_demo_users(db: Session) -> dict[str, User]:
    for email, values in _DEMO_USERS.items():
        db.execute(
            update(User)
            .where(User.email == email)
            .values(name=values["name"], role=values["role"].value)
        )
    db.expire_all()
    return {
        user.email: user
        for user in db.scalars(select(User).where(User.email.in_(_DEMO_USERS)))
    }


def reset_demo_data(
    db: Session,
    actor: User,
    *,
    settings: Settings,
    engine: Engine,
    confirmation: object,
) -> DemoResetResult:
    """Reset disposable demo data after permission, gate, and confirmation checks."""
    require_user_permission(actor, Permission.RESET_DEMO)
    reason = demo_reset_unavailable_reason(settings, engine)
    if reason is not None:
        raise HTTPException(status_code=409, detail=reason)
    if not isinstance(confirmation, str) or confirmation.strip() != RESET_CONFIRMATION_PHRASE:
        raise HTTPException(
            status_code=422,
            detail=f'Type "{RESET_CONFIRMATION_PHRASE}" to confirm the demo reset.',
        )

    actor_id = actor.id
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("Demo reset requires a session with no pending changes.")
    db.rollback()
    try:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        actor_row = db.get(User, actor_id, populate_existing=True)
        if actor_row is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        require_user_permission(actor_row, Permission.RESET_DEMO)
        _validate_demo_accounts(db)

        triggers = _drop_triggers(db)
        _clear_records(db)
        users = _restore_demo_users(db)

        counts = seed_data._empty_counts()
        laboratories = seed_data._seed_laboratories(db, counts)
        seed_data._seed_assignments_and_inventory(
            db,
            laboratories,
            users["laboran@ui.ac.id"],
            counts,
        )
        for trigger_sql in triggers:
            db.execute(text(trigger_sql))
        db.commit()
    except OperationalError as exc:
        db.rollback()
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            raise HTTPException(status_code=409, detail=LOCK_BUSY_MESSAGE) from exc
        raise
    except Exception:
        db.rollback()
        raise

    return DemoResetResult(
        laboratories=counts["laboratories"]["inserted"],
        equipment=counts["equipment"]["inserted"],
        reagents=counts["reagents"]["inserted"],
    )
