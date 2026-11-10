from __future__ import annotations
from datetime import datetime, timezone
from typing import List, TYPE_CHECKING
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, UTCDateTime
from app.models.enums import UserRole

if TYPE_CHECKING:
    from app.models.laboratory import UserLaboratory
    from app.models.reservation import Reservation
    from app.models.incident import EquipmentIncident, IncidentLog, RepairProposal


class User(Base):
    """
    User accounts across the four authorized roles:
    ADMIN, LAB_ASSISTANT, STUDENT, and RESEARCHER.
    """
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    email: Mapped[str] = mapped_column(String(150), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=UserRole.STUDENT,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    laboratory_assignments: Mapped[List[UserLaboratory]] = relationship(
        "UserLaboratory",
        back_populates="user",
        cascade="all, delete-orphan",
    )
    reservations: Mapped[List[Reservation]] = relationship(
        "Reservation",
        foreign_keys="Reservation.user_id",
        back_populates="user",
        passive_deletes="all",
    )
    reviewed_reservations: Mapped[List[Reservation]] = relationship(
        "Reservation",
        foreign_keys="Reservation.reviewed_by_id",
        back_populates="reviewed_by",
    )
    reported_incidents: Mapped[List[EquipmentIncident]] = relationship(
        "EquipmentIncident",
        foreign_keys="EquipmentIncident.reported_by_id",
        back_populates="reported_by",
        passive_deletes="all",
    )
    assessed_incidents: Mapped[List[EquipmentIncident]] = relationship(
        "EquipmentIncident",
        foreign_keys="EquipmentIncident.assessed_by_id",
        back_populates="assessed_by",
    )
    determined_responsibility_incidents: Mapped[List[EquipmentIncident]] = relationship(
        "EquipmentIncident",
        foreign_keys="EquipmentIncident.responsibility_determined_by_id",
        back_populates="responsibility_determined_by",
    )
    incident_logs: Mapped[List[IncidentLog]] = relationship(
        "IncidentLog",
        back_populates="actor",
        passive_deletes="all",
    )
    proposed_repairs: Mapped[List[RepairProposal]] = relationship(
        "RepairProposal",
        foreign_keys="RepairProposal.created_by_id",
        back_populates="created_by",
        passive_deletes="all",
    )
    decided_repairs: Mapped[List[RepairProposal]] = relationship(
        "RepairProposal",
        foreign_keys="RepairProposal.decided_by_id",
        back_populates="decided_by",
    )

    def __repr__(self) -> str:
        return f"<User(id={self.id}, name='{self.name}', role='{self.role}', email='{self.email}')>"

