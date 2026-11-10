from __future__ import annotations
from datetime import datetime, timezone
from typing import Optional, List, TYPE_CHECKING
from sqlalchemy import String, Text, DateTime, Float, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.enums import (
    IncidentSeverity,
    IncidentStatus,
    ResponsibilityVerdict,
    ResolutionType,
    FundingSource,
    ProposalApprovalStatus,
)

if TYPE_CHECKING:
    from app.models.equipment import Equipment
    from app.models.laboratory import Laboratory
    from app.models.user import User


class EquipmentIncident(Base):
    """
    Documentation of equipment damage, faults, or breakdowns.
    Enforces a strict separation between blame-free initial reporting,
    technical damage assessment, responsibility determination, and funding decisions.
    """
    __tablename__ = "equipment_incidents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipment.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    laboratory_id: Mapped[int] = mapped_column(
        ForeignKey("laboratories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    reported_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    incident_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    initial_severity: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=IncidentSeverity.MINOR,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=IncidentStatus.REPORTED,
        index=True,
    )

    # Technical Assessment Fields (Completed by Laboran)
    technical_findings: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    verified_severity: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    assessed_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    assessed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Responsibility Assessment Fields (Decoupled from reporter and funding)
    responsibility_verdict: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ResponsibilityVerdict.PENDING_ASSESSMENT,
    )
    responsibility_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    responsible_party_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    responsibility_determined_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    responsibility_determined_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    equipment: Mapped[Equipment] = relationship(
        "Equipment",
        back_populates="incidents",
    )
    laboratory: Mapped[Laboratory] = relationship(
        "Laboratory",
        back_populates="incidents",
    )
    reported_by: Mapped[User] = relationship(
        "User",
        foreign_keys=[reported_by_id],
        back_populates="reported_incidents",
    )
    assessed_by: Mapped[Optional[User]] = relationship(
        "User",
        foreign_keys=[assessed_by_id],
        back_populates="assessed_incidents",
    )
    responsible_party: Mapped[Optional[User]] = relationship(
        "User",
        foreign_keys=[responsible_party_id],
    )
    responsibility_determined_by: Mapped[Optional[User]] = relationship(
        "User",
        foreign_keys=[responsibility_determined_by_id],
        back_populates="determined_responsibility_incidents",
    )
    logs: Mapped[List[IncidentLog]] = relationship(
        "IncidentLog",
        back_populates="incident",
        cascade="all, delete-orphan",
    )
    proposals: Mapped[List[RepairProposal]] = relationship(
        "RepairProposal",
        back_populates="incident",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return (
            f"<EquipmentIncident(id={self.id}, equipment_id={self.equipment_id}, "
            f"severity='{self.initial_severity}', status='{self.status}')>"
        )


class IncidentLog(Base):
    """
    Audit history recording status changes, technical assessments,
    and equipment restriction events across an incident's lifecycle.
    """
    __tablename__ = "incident_logs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("equipment_incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )

    # Relationships
    incident: Mapped[EquipmentIncident] = relationship(
        "EquipmentIncident",
        back_populates="logs",
    )
    actor: Mapped[User] = relationship(
        "User",
        back_populates="incident_logs",
    )

    def __repr__(self) -> str:
        return f"<IncidentLog(id={self.id}, incident_id={self.incident_id}, action='{self.action_type}')>"


class RepairProposal(Base):
    """
    Proposals for equipment repair, vendor servicing, or replacement.
    Maintains a strict separation between the Laboran's proposed resolution & funding source,
    and the Administrator's final approved decision.
    """
    __tablename__ = "repair_proposals"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("equipment_incidents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Laboran Proposal Stage
    proposed_resolution_type: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ResolutionType.INTERNAL_REPAIR,
    )
    proposed_estimated_cost: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.0,
    )
    proposed_funding_source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=FundingSource.LAB_BUDGET,
    )
    proposal_notes: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Administrator Decision Stage
    approval_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=ProposalApprovalStatus.PENDING_APPROVAL,
        index=True,
    )
    final_approved_cost: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    final_funding_source: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    admin_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decided_by_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    decided_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    # Relationships
    incident: Mapped[EquipmentIncident] = relationship(
        "EquipmentIncident",
        back_populates="proposals",
    )
    created_by: Mapped[User] = relationship(
        "User",
        foreign_keys=[created_by_id],
        back_populates="proposed_repairs",
    )
    decided_by: Mapped[Optional[User]] = relationship(
        "User",
        foreign_keys=[decided_by_id],
        back_populates="decided_repairs",
    )

    def __repr__(self) -> str:
        return (
            f"<RepairProposal(id={self.id}, incident_id={self.incident_id}, "
            f"status='{self.approval_status}', est_cost={self.proposed_estimated_cost})>"
        )

