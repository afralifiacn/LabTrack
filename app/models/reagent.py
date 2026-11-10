from __future__ import annotations
from datetime import datetime, date, timezone
from typing import TYPE_CHECKING
from sqlalchemy import String, Date, Float, ForeignKey, Text, CheckConstraint, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, UTCDateTime
from app.models.enums import ReagentUnit
from app.models.normalization import normalize_inventory_text

if TYPE_CHECKING:
    from app.models.laboratory import Laboratory
    from app.models.inventory_audit import InventoryAudit


class Reagent(Base):
    """
    Chemical substances and laboratory consumables.
    Reagents are strictly inventory and alert records; there is no
    borrowing, checkout, or automated consumption tracking.
    """
    __tablename__ = "reagents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    laboratory_id: Mapped[int] = mapped_column(
        ForeignKey("laboratories.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    name_key: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    batch_number: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    batch_number_key: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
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
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    archived_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
        index=True,
    )
    archived_by_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id",
            ondelete="RESTRICT",
            name="fk_reagents_archived_by_id_users",
        ),
        nullable=True,
        index=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "laboratory_id",
            "name_key",
            "batch_number_key",
            name="uq_reagents_lab_name_batch_keys",
        ),
        CheckConstraint("length(trim(name_key)) > 0", name="ck_reagents_name_key_nonblank"),
        CheckConstraint(
            "length(trim(batch_number_key)) > 0",
            name="ck_reagents_batch_number_key_nonblank",
        ),
        CheckConstraint(
            "quantity >= 0 AND quantity <= 1.7976931348623157e308",
            name="ck_reagents_quantity_nonnegative",
        ),
        CheckConstraint(
            "min_threshold >= 0 AND min_threshold <= 1.7976931348623157e308",
            name="ck_reagents_min_threshold_nonnegative",
        ),
        CheckConstraint(
            "(archived_at IS NULL AND archived_by_id IS NULL) OR "
            "(archived_at IS NOT NULL AND archived_by_id IS NOT NULL)",
            name="ck_reagents_archive_actor",
        ),
    )

    # Relationships
    laboratory: Mapped[Laboratory] = relationship(
        "Laboratory",
        back_populates="reagents",
    )
    inventory_audits: Mapped[list[InventoryAudit]] = relationship(
        "InventoryAudit",
        back_populates="reagent",
        passive_deletes="all",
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


@event.listens_for(Reagent, "before_insert")
@event.listens_for(Reagent, "before_update")
def _synchronize_reagent_keys(_mapper, _connection, reagent: Reagent) -> None:
    reagent.name_key = normalize_inventory_text(reagent.name)
    reagent.batch_number_key = normalize_inventory_text(reagent.batch_number)

