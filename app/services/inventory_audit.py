import json
import math
from datetime import date, datetime, timezone
from enum import Enum

from sqlalchemy.orm import Session

from app.models import (
    Equipment,
    InventoryAudit,
    InventoryAuditAction,
    Reagent,
    User,
)


_SNAPSHOT_FIELDS = {
    Equipment: (
        "laboratory_id",
        "asset_code",
        "asset_code_key",
        "name",
        "brand_model",
        "storage_location",
        "condition",
        "operational_status",
        "is_manually_restricted",
        "archived_at",
        "archived_by_id",
    ),
    Reagent: (
        "laboratory_id",
        "name",
        "name_key",
        "batch_number",
        "batch_number_key",
        "quantity",
        "unit",
        "min_threshold",
        "storage_location",
        "expiration_date",
        "archived_at",
        "archived_by_id",
    ),
}


def _serialize_value(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Audit snapshot datetimes must be timezone-aware.")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Audit snapshots cannot contain non-finite numbers.")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"Unsupported audit snapshot value type: {type(value).__name__}")


def serialize_inventory_snapshot(record: Equipment | Reagent) -> str:
    """Serialize an allowlisted server-side inventory snapshot canonically."""
    fields = _SNAPSHOT_FIELDS.get(type(record))
    if fields is None:
        raise TypeError("Only Equipment and Reagent records can be snapshotted.")
    values = {field: _serialize_value(getattr(record, field)) for field in fields}
    return json.dumps(
        values,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def record_inventory_audit(
    db: Session,
    *,
    actor: User,
    record: Equipment | Reagent,
    action: InventoryAuditAction,
    before_values: str | None = None,
    occurred_at: datetime | None = None,
) -> InventoryAudit:
    """Add an immutable inventory audit row without committing the session."""
    if not isinstance(action, InventoryAuditAction):
        action = InventoryAuditAction(action)

    if occurred_at is None:
        occurred_at = datetime.now(timezone.utc)
    elif occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        raise ValueError("Inventory audit timestamps must be timezone-aware.")

    after_values = serialize_inventory_snapshot(record)
    if isinstance(record, Equipment):
        equipment_id = record.id
        reagent_id = None
    elif isinstance(record, Reagent):
        equipment_id = None
        reagent_id = record.id
    else:
        raise TypeError("Only Equipment and Reagent records can be audited.")

    audit = InventoryAudit(
        equipment_id=equipment_id,
        reagent_id=reagent_id,
        actor_id=actor.id,
        action=action.value,
        occurred_at=occurred_at,
        before_values=before_values,
        after_values=after_values,
    )
    db.add(audit)
    return audit
