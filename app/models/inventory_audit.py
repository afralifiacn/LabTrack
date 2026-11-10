from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy import CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, UTCDateTime
from app.models.enums import InventoryAuditAction

if TYPE_CHECKING:
    from app.models.equipment import Equipment
    from app.models.reagent import Reagent
    from app.models.user import User


class InventoryAudit(Base):
    """Immutable history of inventory creation, edits, and archival."""

    __tablename__ = "inventory_audits"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    equipment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "equipment.id",
            ondelete="RESTRICT",
            name="fk_inventory_audits_equipment_id_equipment",
        ),
        nullable=True,
        index=True,
    )
    reagent_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "reagents.id",
            ondelete="RESTRICT",
            name="fk_inventory_audits_reagent_id_reagents",
        ),
        nullable=True,
        index=True,
    )
    actor_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            ondelete="RESTRICT",
            name="fk_inventory_audits_actor_id_users",
        ),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    before_values: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    after_values: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "(equipment_id IS NOT NULL AND reagent_id IS NULL) OR "
            "(equipment_id IS NULL AND reagent_id IS NOT NULL)",
            name="ck_inventory_audits_one_entity",
        ),
        CheckConstraint(
            "action IN ('CREATE', 'UPDATE', 'ARCHIVE')",
            name="ck_inventory_audits_action",
        ),
        CheckConstraint(
            "(action = 'CREATE' AND before_values IS NULL AND after_values IS NOT NULL) OR "
            "(action IN ('UPDATE', 'ARCHIVE') AND before_values IS NOT NULL "
            "AND after_values IS NOT NULL)",
            name="ck_inventory_audits_action_snapshots",
        ),
    )

    equipment: Mapped[Optional[Equipment]] = relationship(
        "Equipment",
        back_populates="inventory_audits",
    )
    reagent: Mapped[Optional[Reagent]] = relationship(
        "Reagent",
        back_populates="inventory_audits",
    )
    actor: Mapped[User] = relationship("User")


__all__ = ["InventoryAudit", "InventoryAuditAction"]