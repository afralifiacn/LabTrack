from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING
from sqlalchemy import String, Text, DateTime, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.user import User
    from app.models.equipment import Equipment
    from app.models.reagent import Reagent
    from app.models.incident import EquipmentIncident


class Laboratory(Base):
    """
    Represents one of the six specialized laboratory units at the
    Faculty of Pharmacy, Universitas Indonesia.
    """
    __tablename__ = "laboratories"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    room_location: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    assistants: Mapped[List[UserLaboratory]] = relationship(
        "UserLaboratory",
        back_populates="laboratory",
        cascade="all, delete-orphan",
    )
    equipment: Mapped[List[Equipment]] = relationship(
        "Equipment",
        back_populates="laboratory",
        cascade="all, delete-orphan",
    )
    reagents: Mapped[List[Reagent]] = relationship(
        "Reagent",
        back_populates="laboratory",
        cascade="all, delete-orphan",
    )
    incidents: Mapped[List[EquipmentIncident]] = relationship(
        "EquipmentIncident",
        back_populates="laboratory",
    )

    def __repr__(self) -> str:
        return f"<Laboratory(id={self.id}, code='{self.code}', name='{self.name}')>"


class UserLaboratory(Base):
    """
    Flexible Many-to-Many junction mapping Laboratory Assistants
    to one or more assigned laboratories.
    """
    __tablename__ = "user_laboratories"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    laboratory_id: Mapped[int] = mapped_column(
        ForeignKey("laboratories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint("user_id", "laboratory_id", name="uq_user_laboratory"),
    )

    # Relationships
    user: Mapped[User] = relationship(
        "User",
        back_populates="laboratory_assignments",
    )
    laboratory: Mapped[Laboratory] = relationship(
        "Laboratory",
        back_populates="assistants",
    )

    def __repr__(self) -> str:
        return f"<UserLaboratory(user_id={self.user_id}, laboratory_id={self.laboratory_id})>"

