"""Transactional reservation submission, review, and cancellation services."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import and_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.authorization import Permission, require_user_permission
from app.core.timezone import format_wib, parse_wib_datetime
from app.models import Equipment, Reservation, ReservationStatus, User
from app.services.authorization import (
    get_scoped_equipment,
    get_scoped_reservation,
    require_owner_access,
)


MINIMUM_DURATION = timedelta(minutes=30)
MAX_PURPOSE_LENGTH = 2000
MAX_REJECTION_REASON_LENGTH = 500
LOCK_BUSY_MESSAGE = "Reservation review is busy. Please retry."


@dataclass(frozen=True)
class ApprovalResult:
    """Outcome of an approval, including automatic rejections."""

    reservation: Reservation
    auto_rejected_ids: tuple[int, ...]
    decision_at: datetime


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _required_text(value: object, field: str, max_length: int) -> str:
    if value is None:
        raise _invalid(f"{field} is required.")
    if not isinstance(value, str):
        raise _invalid(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        raise _invalid(f"{field} is required.")
    if len(cleaned) > max_length:
        raise _invalid(f"{field} must be at most {max_length} characters.")
    return cleaned


def _positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise _invalid(f"{field} must be a positive integer.")
    return value


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _actor_id(actor: User | None) -> int:
    """Capture the actor's primary key before the session transaction is reset."""
    if not isinstance(actor, User):
        raise HTTPException(status_code=401, detail="Authentication required.")
    actor_id = actor.id
    if isinstance(actor_id, bool) or not isinstance(actor_id, int) or actor_id <= 0:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return actor_id


def _reload_actor(
    db: Session,
    actor_id: int,
    permission: Permission,
) -> User:
    """Reload the actor inside the current transaction and recheck permission."""
    db_actor = db.get(User, actor_id, populate_existing=True)
    if db_actor is None:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return require_user_permission(db_actor, permission)


def _parse_datetime(value: object, field: str) -> datetime:
    try:
        return parse_wib_datetime(value)
    except ValueError as exc:
        raise _invalid(f"{field} must be a valid WIB datetime.") from exc


def _validate_window(start: datetime, end: datetime, now: datetime) -> None:
    if end <= start:
        raise _invalid("End time must be after start time.")
    if start <= now:
        raise _invalid("Start time must be in the future.")
    if end - start < MINIMUM_DURATION:
        raise _invalid("Reservation duration must be at least 30 minutes.")


def _require_eligible_equipment(equipment: Equipment) -> None:
    if equipment.archived_at is not None:
        raise HTTPException(
            status_code=409,
            detail="Archived equipment cannot be reserved.",
        )
    if not equipment.is_reservable:
        raise HTTPException(
            status_code=409,
            detail="Equipment is not available for reservation.",
        )


def _overlap_clause(start: datetime, end: datetime):
    """Half-open interval overlap: adjacent reservations do not conflict."""
    return and_(
        Reservation.start_time < end,
        Reservation.end_time > start,
    )


def _ensure_clean(db: Session) -> None:
    """Refuse to discard uncommitted caller changes while acquiring the lock."""
    if db.new or db.dirty or db.deleted:
        raise RuntimeError(
            "Reservation transitions require a session with no pending changes."
        )


def _is_lock_error(exc: OperationalError) -> bool:
    message = str(exc).lower()
    return "locked" in message or "busy" in message


@contextmanager
def _immediate_transaction(db: Session):
    """Acquire SQLite's write lock up front, then commit or roll back atomically.

    The request session has usually already opened a read-only transaction
    while resolving the current user. Ending that transaction before
    ``BEGIN IMMEDIATE`` avoids nesting a database transaction inside
    SQLAlchemy's implicit one. Transition services verify there are no
    uncommitted changes, so nothing can be silently discarded.
    """
    _ensure_clean(db)
    db.rollback()
    try:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if _is_lock_error(exc):
            raise HTTPException(status_code=409, detail=LOCK_BUSY_MESSAGE) from exc
        raise
    except Exception:
        db.rollback()
        raise


def create_reservation(
    db: Session,
    actor: User | None,
    *,
    equipment_id: object,
    start_time: object,
    end_time: object,
    purpose: object,
    now: datetime | None = None,
) -> Reservation:
    """Submit a PENDING reservation request; overlapping pending requests are allowed."""
    actor_id = _actor_id(actor)
    resolved_actor = _reload_actor(db, actor_id, Permission.CREATE_RESERVATION)
    equipment_id = _positive_int(equipment_id, "equipment_id")
    equipment = get_scoped_equipment(db, resolved_actor, equipment_id)
    _require_eligible_equipment(equipment)

    start_utc = _parse_datetime(start_time, "start_time")
    end_utc = _parse_datetime(end_time, "end_time")
    current = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    _validate_window(start_utc, end_utc, current)
    cleaned_purpose = _required_text(purpose, "purpose", MAX_PURPOSE_LENGTH)

    reservation = Reservation(
        equipment_id=equipment.id,
        user_id=resolved_actor.id,
        start_time=start_utc,
        end_time=end_utc,
        purpose=cleaned_purpose,
        status=ReservationStatus.PENDING.value,
    )
    try:
        db.add(reservation)
        db.commit()
    except OperationalError as exc:
        db.rollback()
        if _is_lock_error(exc):
            raise HTTPException(status_code=409, detail=LOCK_BUSY_MESSAGE) from exc
        raise
    except Exception:
        db.rollback()
        raise
    return reservation


def approve_reservation(
    db: Session,
    actor: User | None,
    reservation_id: object,
    *,
    now: datetime | None = None,
) -> ApprovalResult:
    """Approve one reservation and auto-reject overlapping pending requests.

    The target, its eligibility, and every conflicting pending request are
    evaluated inside a single ``BEGIN IMMEDIATE`` transaction. The approval and
    all automatic rejections share ``reviewed_by_id`` and ``reviewed_at``.
    """
    actor_id = _actor_id(actor)
    reservation_id = _positive_int(reservation_id, "reservation_id")
    decision_at = _as_utc(now) if now is not None else datetime.now(timezone.utc)
    auto_rejected_ids: list[int] = []

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.REVIEW_RESERVATIONS,
        )
        reservation = get_scoped_reservation(db, resolved_actor, reservation_id)
        if reservation.status != ReservationStatus.PENDING.value:
            raise HTTPException(
                status_code=409,
                detail="Only pending reservations can be approved.",
            )
        if reservation.user_id == resolved_actor.id:
            raise HTTPException(
                status_code=403,
                detail="Laboran cannot approve their own reservation.",
            )

        equipment = db.get(
            Equipment,
            reservation.equipment_id,
            populate_existing=True,
        )
        if equipment is None:
            raise HTTPException(status_code=404, detail="Resource not found.")
        _require_eligible_equipment(equipment)

        overlapping_approved_id = db.scalar(
            select(Reservation.id)
            .where(
                Reservation.equipment_id == reservation.equipment_id,
                Reservation.status == ReservationStatus.APPROVED.value,
                Reservation.id != reservation.id,
                _overlap_clause(reservation.start_time, reservation.end_time),
            )
            .limit(1)
        )
        if overlapping_approved_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Timeslot conflicts with an approved reservation.",
            )

        reservation.status = ReservationStatus.APPROVED.value
        reservation.reviewed_by_id = resolved_actor.id
        reservation.reviewed_at = decision_at
        reservation.rejection_reason = None

        overlapping_pending = list(
            db.scalars(
                select(Reservation).where(
                    Reservation.equipment_id == reservation.equipment_id,
                    Reservation.status == ReservationStatus.PENDING.value,
                    Reservation.id != reservation.id,
                    _overlap_clause(reservation.start_time, reservation.end_time),
                )
            ).all()
        )
        if overlapping_pending:
            reason = (
                "Automatically rejected: timeslot conflict with approved "
                f"reservation #{reservation.id} "
                f"({format_wib(reservation.start_time)} - "
                f"{format_wib(reservation.end_time)} WIB)."
            )
            for other in overlapping_pending:
                other.status = ReservationStatus.REJECTED.value
                other.reviewed_by_id = resolved_actor.id
                other.reviewed_at = decision_at
                other.rejection_reason = reason
                auto_rejected_ids.append(other.id)

    return ApprovalResult(
        reservation=reservation,
        auto_rejected_ids=tuple(auto_rejected_ids),
        decision_at=decision_at,
    )


def reject_reservation(
    db: Session,
    actor: User | None,
    reservation_id: object,
    *,
    reason: object,
    now: datetime | None = None,
) -> Reservation:
    """Manually reject one pending reservation with a required reason."""
    actor_id = _actor_id(actor)
    reservation_id = _positive_int(reservation_id, "reservation_id")
    decision_at = _as_utc(now) if now is not None else datetime.now(timezone.utc)

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.REVIEW_RESERVATIONS,
        )
        reservation = get_scoped_reservation(db, resolved_actor, reservation_id)
        if reservation.status != ReservationStatus.PENDING.value:
            raise HTTPException(
                status_code=409,
                detail="Only pending reservations can be rejected.",
            )
        cleaned_reason = _required_text(
            reason,
            "rejection_reason",
            MAX_REJECTION_REASON_LENGTH,
        )
        reservation.status = ReservationStatus.REJECTED.value
        reservation.reviewed_by_id = resolved_actor.id
        reservation.reviewed_at = decision_at
        reservation.rejection_reason = cleaned_reason
    return reservation


def cancel_reservation(
    db: Session,
    actor: User | None,
    reservation_id: object,
) -> Reservation:
    """Cancel the actor's own PENDING reservation."""
    actor_id = _actor_id(actor)
    reservation_id = _positive_int(reservation_id, "reservation_id")

    with _immediate_transaction(db):
        resolved_actor = _reload_actor(
            db,
            actor_id,
            Permission.CANCEL_OWN_RESERVATION,
        )
        reservation = get_scoped_reservation(db, resolved_actor, reservation_id)
        require_owner_access(resolved_actor, reservation.user_id)
        if reservation.status != ReservationStatus.PENDING.value:
            raise HTTPException(
                status_code=409,
                detail="Only pending reservations can be cancelled.",
            )
        reservation.status = ReservationStatus.CANCELLED.value
        reservation.reviewed_by_id = None
        reservation.reviewed_at = None
        reservation.rejection_reason = None
    return reservation
