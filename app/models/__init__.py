"""
SQLAlchemy ORM models package for LabTrack.
Exposes the domain entities and all associated status enums.
Importing this package registers all models with Base.metadata.
"""

from app.models.laboratory import Laboratory, UserLaboratory
from app.models.user import User
from app.models.equipment import Equipment
from app.models.reagent import Reagent
from app.models.reservation import Reservation
from app.models.incident import EquipmentIncident, IncidentLog, RepairProposal
from app.models.inventory_audit import InventoryAudit
from app.models.enums import (
    UserRole,
    EquipmentCondition,
    OperationalStatus,
    ReagentUnit,
    ReservationStatus,
    IncidentSeverity,
    IncidentStatus,
    ResponsibilityVerdict,
    ResolutionType,
    FundingSource,
    ProposalApprovalStatus,
    IncidentActionType,
    InventoryAuditAction,
)

__all__ = [
    # Core nine entities
    "Laboratory",
    "User",
    "UserLaboratory",
    "Equipment",
    "Reagent",
    "Reservation",
    "EquipmentIncident",
    "IncidentLog",
    "RepairProposal",
    "InventoryAudit",
    # Domain enums
    "UserRole",
    "EquipmentCondition",
    "OperationalStatus",
    "ReagentUnit",
    "ReservationStatus",
    "IncidentSeverity",
    "IncidentStatus",
    "ResponsibilityVerdict",
    "ResolutionType",
    "FundingSource",
    "ProposalApprovalStatus",
    "IncidentActionType",
    "InventoryAuditAction",
]

