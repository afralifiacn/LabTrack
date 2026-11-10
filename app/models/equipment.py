from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING
from sqlalchemy import String, Boolean, ForeignKey, Text, CheckConstraint, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, UTCDateTime
from app.models.enums import EquipmentCondition, OperationalStatus
from app.models.normalization import normalize_asset_code

if TYPE_CHECKING:
    from app.models.laboratory import Laboratory
    from app.models.reservation import Reservation
    from app.models.incident import EquipmentIncident
    from app.models.inventory_audit import InventoryAudit


class Equipment(Base):
    """
    Individual physical instrument records. Each physical machine is tracked
    as a distinct asset with a unique asset code.
    """
    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    laboratory_id: Mapped[int] = mapped_column(
        ForeignKey("laboratories.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    asset_code: Mapped[str] = mapped_column(
        String(50),
        unique=True,
        nullable=False,
        index=True,
    )
    asset_code_key: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    brand_model: Mapped[Optional[str]] = mapped_column(String(150), nullable=True)
    storage_location: Mapped[str] = mapped_column(String(150), nullable=False)
    condition: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=EquipmentCondition.GOOD,
    )
    operational_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=OperationalStatus.AVAILABLE,
        index=True,
    )
    is_manually_restricted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    archived_at: Mapped[Optional[datetime]] = mapped_column(
        UTCDateTime(),
        nullable=True,
        index=True,
    )
    archived_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey(
            "users.id",
            ondelete="RESTRICT",
            name="fk_equipment_archived_by_id_users",
        ),
        nullable=True,
        index=True,
    )

    __table_args__ = (
        UniqueConstraint("asset_code_key", name="uq_equipment_asset_code_key"),
        CheckConstraint(
            "length(trim(asset_code_key)) > 0",
            name="ck_equipment_asset_code_key_nonblank",
        ),
        CheckConstraint(
            "(archived_at IS NULL AND archived_by_id IS NULL) OR "
            "(archived_at IS NOT NULL AND archived_by_id IS NOT NULL)",
            name="ck_equipment_archive_actor",
        ),
    )

    # Relationships
    laboratory: Mapped[Laboratory] = relationship(
        "Laboratory",
        back_populates="equipment",
    )
    reservations: Mapped[List[Reservation]] = relationship(
        "Reservation",
        back_populates="equipment",
        passive_deletes="all",
    )
    incidents: Mapped[List[EquipmentIncident]] = relationship(
        "EquipmentIncident",
        back_populates="equipment",
        passive_deletes="all",
    )
    inventory_audits: Mapped[List[InventoryAudit]] = relationship(
        "InventoryAudit",
        back_populates="equipment",
        passive_deletes="all",
    )

    @property
    def is_reservable(self) -> bool:
        """
        Determines whether the equipment is eligible for reservation.
        Eligibility rules (from Technical Plan Section 5.1):
        - If is_manually_restricted is True -> NOT reservable
        - If operational_status is OUT_OF_SERVICE or UNDER_MAINTENANCE -> NOT reservable
        - If operational_status is AVAILABLE -> reservable
        - If operational_status is NEEDS_INSPECTION and not manually restricted -> reservable
        """
        if self.is_manually_restricted:
            return False
        if self.operational_status in (
            OperationalStatus.OUT_OF_SERVICE,
            OperationalStatus.UNDER_MAINTENANCE,
        ):
            return False
        if self.operational_status in (
            OperationalStatus.AVAILABLE,
            OperationalStatus.NEEDS_INSPECTION,
        ):
            return True
        return False

    def __repr__(self) -> str:
        return (
            f"<Equipment(id={self.id}, asset_code='{self.asset_code}', "
            f"name='{self.name}', status='{self.operational_status}')>"
        )


@event.listens_for(Equipment, "before_insert")
@event.listens_for(Equipment, "before_update")
def _synchronize_asset_code_key(_mapper, _connection, equipment: Equipment) -> None:
    equipment.asset_code = normalize_asset_code(equipment.asset_code)
    equipment.asset_code_key = equipment.asset_code

