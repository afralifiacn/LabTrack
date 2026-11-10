from __future__ import annotations
from datetime import datetime, date, timezone
from typing import TYPE_CHECKING
from sqlalchemy import String, DateTime, Date, Float, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import ReagentUnit

if TYPE_CHECKING:
    from app.models.laboratory import Laboratory


class Reagent(Base):
    """
    Chemical substances and laboratory consumables.
    Reagents are strictly inventory and alert records; there is no
    borrowing, checkout, or automated consumption tracking.
    """
    __tablename__ = "reagents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    laboratory_id: Mapped[int] = mapped_column(
        ForeignKey("laboratories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    batch_number: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    quantity: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unit: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=ReagentUnit.ML,
    )
    min_threshold: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    storage_location: Mapped[str] = mapped_column(String(150), nullable=False)
    expiration_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    laboratory: Mapped[Laboratory] = relationship(
        "Laboratory",
        back_populates="reagents",
    )

    @property
    def is_low_stock(self) -> bool:
        """Indicates whether remaining stock is at or below the minimum threshold."""
        return self.quantity <= self.min_threshold

    @property
    def is_expired(self) -> bool:
        """Indicates whether the expiration date has passed."""
        return self.expiration_date < date.today()

    @property
    def is_approaching_expiry(self) -> bool:
        """Indicates whether the expiration date is within 30 days and not yet expired."""
        today = date.today()
        days_remaining = (self.expiration_date - today).days
        return 0 <= days_remaining <= 30

    def __repr__(self) -> str:
        return (
            f"<Reagent(id={self.id}, name='{self.name}', batch='{self.batch_number}', "
            f"qty={self.quantity} {self.unit}, expires={self.expiration_date})>"
        )

