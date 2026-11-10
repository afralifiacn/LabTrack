"""Frozen SQLAlchemy metadata for the database schema before Sprint 3C.

Do not derive this metadata from app.models.Base; it is the historical baseline
used for fresh-install revision 0001 and legacy-database preflight.
"""

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)


LEGACY_METADATA = MetaData()

Table(
    "laboratories",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column("name", String(200), nullable=False),
    Column("code", String(50), nullable=False),
    Column("room_location", String(200), nullable=False),
    Column("description", Text, nullable=True),
    Column("created_at", DateTime, nullable=False),
    Index("ix_laboratories_code", "code", unique=True),
)

Table(
    "users",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column("name", String(150), nullable=False),
    Column("email", String(150), nullable=False),
    Column("password_hash", String(255), nullable=False),
    Column("role", String(50), nullable=False),
    Column("created_at", DateTime, nullable=False),
    Index("ix_users_email", "email", unique=True),
    Index("ix_users_role", "role"),
)

Table(
    "user_laboratories",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column(
        "laboratory_id",
        Integer,
        ForeignKey("laboratories.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("assigned_at", DateTime, nullable=False),
    UniqueConstraint("user_id", "laboratory_id", name="uq_user_laboratory"),
    Index("ix_user_laboratories_user_id", "user_id"),
    Index("ix_user_laboratories_laboratory_id", "laboratory_id"),
)

Table(
    "equipment",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "laboratory_id",
        Integer,
        ForeignKey("laboratories.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("asset_code", String(50), nullable=False),
    Column("name", String(200), nullable=False),
    Column("brand_model", String(150), nullable=True),
    Column("storage_location", String(150), nullable=False),
    Column("condition", String(50), nullable=False),
    Column("operational_status", String(50), nullable=False),
    Column("is_manually_restricted", Boolean, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Index("ix_equipment_laboratory_id", "laboratory_id"),
    Index("ix_equipment_asset_code", "asset_code", unique=True),
    Index("ix_equipment_operational_status", "operational_status"),
    Index("ix_equipment_is_manually_restricted", "is_manually_restricted"),
)

Table(
    "reagents",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "laboratory_id",
        Integer,
        ForeignKey("laboratories.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("name", String(200), nullable=False),
    Column("batch_number", String(100), nullable=False),
    Column("quantity", Float, nullable=False),
    Column("unit", String(20), nullable=False),
    Column("min_threshold", Float, nullable=False),
    Column("storage_location", String(150), nullable=False),
    Column("expiration_date", Date, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Index("ix_reagents_laboratory_id", "laboratory_id"),
    Index("ix_reagents_batch_number", "batch_number"),
    Index("ix_reagents_expiration_date", "expiration_date"),
)

Table(
    "reservations",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "equipment_id",
        Integer,
        ForeignKey("equipment.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
    Column("start_time", DateTime, nullable=False),
    Column("end_time", DateTime, nullable=False),
    Column("purpose", Text, nullable=False),
    Column("status", String(50), nullable=False),
    Column(
        "reviewed_by_id",
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("reviewed_at", DateTime, nullable=True),
    Column("rejection_reason", Text, nullable=True),
    Column("created_at", DateTime, nullable=False),
    CheckConstraint("end_time > start_time", name="check_reservation_time_window"),
    Index("ix_reservations_equipment_id", "equipment_id"),
    Index("ix_reservations_user_id", "user_id"),
    Index("ix_reservations_start_time", "start_time"),
    Index("ix_reservations_end_time", "end_time"),
    Index("ix_reservations_status", "status"),
    Index("ix_reservations_equipment_status", "equipment_id", "status"),
    Index(
        "ix_reservations_equipment_interval",
        "equipment_id",
        "start_time",
        "end_time",
    ),
)

Table(
    "equipment_incidents",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "equipment_id",
        Integer,
        ForeignKey("equipment.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "laboratory_id",
        Integer,
        ForeignKey("laboratories.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column(
        "reported_by_id",
        Integer,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("incident_date", DateTime, nullable=False),
    Column("initial_severity", String(50), nullable=False),
    Column("description", Text, nullable=False),
    Column("status", String(50), nullable=False),
    Column("technical_findings", Text, nullable=True),
    Column("verified_severity", String(50), nullable=True),
    Column(
        "assessed_by_id",
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("assessed_at", DateTime, nullable=True),
    Column("responsibility_verdict", String(50), nullable=False),
    Column("responsibility_notes", Text, nullable=True),
    Column(
        "responsible_party_id",
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column(
        "responsibility_determined_by_id",
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("responsibility_determined_at", DateTime, nullable=True),
    Column("created_at", DateTime, nullable=False),
    Index("ix_equipment_incidents_equipment_id", "equipment_id"),
    Index("ix_equipment_incidents_laboratory_id", "laboratory_id"),
    Index("ix_equipment_incidents_reported_by_id", "reported_by_id"),
    Index("ix_equipment_incidents_incident_date", "incident_date"),
    Index("ix_equipment_incidents_status", "status"),
)

Table(
    "incident_logs",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "incident_id",
        Integer,
        ForeignKey("equipment_incidents.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("actor_id", Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
    Column("action_type", String(100), nullable=False),
    Column("summary", Text, nullable=False),
    Column("timestamp", DateTime, nullable=False),
    Index("ix_incident_logs_incident_id", "incident_id"),
    Index("ix_incident_logs_actor_id", "actor_id"),
    Index("ix_incident_logs_action_type", "action_type"),
    Index("ix_incident_logs_timestamp", "timestamp"),
)

Table(
    "repair_proposals",
    LEGACY_METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True, nullable=False),
    Column(
        "incident_id",
        Integer,
        ForeignKey("equipment_incidents.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("proposed_resolution_type", String(50), nullable=False),
    Column("proposed_estimated_cost", Float, nullable=False),
    Column("proposed_funding_source", String(50), nullable=False),
    Column("proposal_notes", Text, nullable=False),
    Column("created_by_id", Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
    Column("approval_status", String(50), nullable=False),
    Column("final_approved_cost", Float, nullable=True),
    Column("final_funding_source", String(50), nullable=True),
    Column("admin_notes", Text, nullable=True),
    Column(
        "decided_by_id",
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("decided_at", DateTime, nullable=True),
    Column("created_at", DateTime, nullable=False),
    Index("ix_repair_proposals_incident_id", "incident_id"),
    Index("ix_repair_proposals_created_by_id", "created_by_id"),
    Index("ix_repair_proposals_approval_status", "approval_status"),
)