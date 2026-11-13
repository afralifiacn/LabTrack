from enum import Enum


class UserRole(str, Enum):
    """User access roles in LabTrack."""
    ADMIN = "ADMIN"
    LAB_ASSISTANT = "LAB_ASSISTANT"
    STUDENT = "STUDENT"
    RESEARCHER = "RESEARCHER"


class EquipmentCondition(str, Enum):
    """Physical condition assessment of equipment."""
    EXCELLENT = "EXCELLENT"
    GOOD = "GOOD"
    FAIR = "FAIR"
    DAMAGED = "DAMAGED"


class OperationalStatus(str, Enum):
    """Operational availability status of equipment."""
    AVAILABLE = "AVAILABLE"
    NEEDS_INSPECTION = "NEEDS_INSPECTION"
    OUT_OF_SERVICE = "OUT_OF_SERVICE"
    UNDER_MAINTENANCE = "UNDER_MAINTENANCE"


class ReagentUnit(str, Enum):
    """Measurement units for reagent inventory."""
    ML = "mL"
    L = "L"
    G = "g"
    KG = "kg"
    BOTTLE = "bottle"


class InventoryAuditAction(str, Enum):
    """Inventory lifecycle actions retained in the audit history."""
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    ARCHIVE = "ARCHIVE"


class ReservationStatus(str, Enum):
    """Lifecycle states of an equipment reservation."""
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    COMPLETED = "COMPLETED"


class IncidentSeverity(str, Enum):
    """Severity ratings for equipment damage or malfunctions."""
    MINOR = "MINOR"
    MODERATE = "MODERATE"
    CRITICAL = "CRITICAL"


class IncidentStatus(str, Enum):
    """Lifecycle states of an equipment incident."""
    REPORTED = "REPORTED"
    UNDER_ASSESSMENT = "UNDER_ASSESSMENT"
    PROPOSAL_SUBMITTED = "PROPOSAL_SUBMITTED"
    REPAIR_IN_PROGRESS = "REPAIR_IN_PROGRESS"
    RESOLVED = "RESOLVED"
    CLOSED = "CLOSED"


class ResponsibilityVerdict(str, Enum):
    """Technical responsibility verdict determined by Laboran after assessment."""
    PENDING_ASSESSMENT = "PENDING_ASSESSMENT"
    NORMAL_WEAR_AND_TEAR = "NORMAL_WEAR_AND_TEAR"
    MANUFACTURER_DEFECT = "MANUFACTURER_DEFECT"
    OPERATIONAL_ACCIDENT = "OPERATIONAL_ACCIDENT"
    USER_NEGLIGENCE = "USER_NEGLIGENCE"
    UNRESOLVED = "UNRESOLVED"


class ResolutionType(str, Enum):
    """Proposed resolution pathways for damaged equipment."""
    INTERNAL_REPAIR = "INTERNAL_REPAIR"
    VENDOR_SERVICE = "VENDOR_SERVICE"
    EQUIPMENT_REPLACEMENT = "EQUIPMENT_REPLACEMENT"


class FundingSource(str, Enum):
    """Funding sources for equipment repair or replacement."""
    LAB_BUDGET = "LAB_BUDGET"
    FACULTY_BUDGET = "FACULTY_BUDGET"
    EQUIPMENT_WARRANTY = "EQUIPMENT_WARRANTY"
    INDIVIDUAL_RESTITUTION = "INDIVIDUAL_RESTITUTION"


class ProposalApprovalStatus(str, Enum):
    """Administrative approval states for repair proposals."""
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class IncidentActionType(str, Enum):
    """Audit action types recorded in incident logs."""
    REPORTED = "REPORTED"
    AUTO_RESTRICTED = "AUTO_RESTRICTED"
    FLAGGED_INSPECTION = "FLAGGED_INSPECTION"
    ASSESSED = "ASSESSED"
    EQUIPMENT_RESTRICTED = "EQUIPMENT_RESTRICTED"
    EQUIPMENT_UNRESTRICTED = "EQUIPMENT_UNRESTRICTED"
    EQUIPMENT_STATUS_CHANGED = "EQUIPMENT_STATUS_CHANGED"
    PROPOSAL_CREATED = "PROPOSAL_CREATED"
    PROPOSAL_APPROVED = "PROPOSAL_APPROVED"
    PROPOSAL_REJECTED = "PROPOSAL_REJECTED"
    REPAIR_COMPLETED = "REPAIR_COMPLETED"
    CLOSED = "CLOSED"

