from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from sqlalchemy import String, Text, DateTime, ForeignKey, CheckConstraint, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import ReservationStatus

if TYPE_CHECKING:
    from app.models.equipment import Equipment
    from app.models.user import User


class Reservation(Base):
    """
    Equipment timeslot booking records.
    Coordinates on-site bench usage for stationary laboratory equipment.
    """
    __tablename__ = "reservations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipment.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    end_time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ReservationStatus.PENDING,
        index=True,
    )
    reviewed_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    rejection_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint("end_time > start_time", name="check_reservation_time_window"),
        Index("ix_reservations_equipment_status", "equipment_id", "status"),
        Index("ix_reservations_equipment_interval", "equipment_id", "start_time", "end_time"),
    )

    # Relationships
    equipment: Mapped[Equipment] = relationship(
        "Equipment",
        back_populates="reservations",
    )
    user: Mapped[User] = relationship(
        "User",
        foreign_keys=[user_id],
        back_populates="reservations",
    )
    reviewed_by: Mapped[Optional[User]] = relationship(
        "User",
        foreign_keys=[reviewed_by_id],
        back_populates="reviewed_reservations",
    )

    def __repr__(self) -> str:
        return (
            f"<Reservation(id={self.id}, equipment_id={self.equipment_id}, "
            f"user_id={self.user_id}, status='{self.status}', "
            f"start={self.start_time}, end={self.end_time})>"
        )

