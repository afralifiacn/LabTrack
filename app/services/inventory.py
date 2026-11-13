from __future__ import annotations

import math
from contextlib import contextmanager
from datetime import date, datetime, timezone
from enum import Enum

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Equipment,
    EquipmentCondition,
    InventoryAuditAction,
    OperationalStatus,
    Reagent,
    ReagentUnit,
    Reservation,
    ReservationStatus,
    User,
)
from app.models.normalization import normalize_asset_code, normalize_inventory_text
from app.services.authorization import (
    get_scoped_equipment,
    get_scoped_reagent,
    require_laboratory_access,
    resolve_inventory_actor,
)
from app.services.inventory_audit import (
    record_inventory_audit,
    serialize_inventory_snapshot,
)
from app.services.incidents import evaluate_equipment_status


class _UnsetType:
    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _UnsetType()


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def _required_text(value: object, field: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        raise _invalid(f"{field} is required.")
    if len(cleaned) > max_length:
        raise _invalid(f"{field} must be at most {max_length} characters.")
    return cleaned


def _optional_text(value: object, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _invalid(f"{field} must be text or null.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise _invalid(f"{field} must be at most {max_length} characters.")
    return cleaned


def _asset_code(value: object) -> str:
    if not isinstance(value, str):
        raise _invalid("asset_code must be text.")
    cleaned = normalize_asset_code(value)
    if not cleaned:
        raise _invalid("asset_code is required.")
    if len(cleaned) > 50:
        raise _invalid("asset_code must be at most 50 characters.")
    return cleaned


def _enum_value(value: object, enum_type: type[Enum], field: str) -> str:
    if isinstance(value, enum_type):
        return value.value
    if isinstance(value, str):
        try:
            return enum_type(value).value
        except ValueError as exc:
            raise _invalid(f"Invalid {field}.") from exc
    raise _invalid(f"Invalid {field}.")


def _finite_nonnegative(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{field} must be a number.")
    try:
        number = float(value)
    except (OverflowError, ValueError) as exc:
        raise _invalid(f"{field} must be finite and nonnegative.") from exc
    if not math.isfinite(number) or number < 0:
        raise _invalid(f"{field} must be finite and nonnegative.")
    return number


def _expiration_date(value: object) -> date:
    if not isinstance(value, date) or isinstance(value, datetime):
        raise _invalid("expiration_date must be a valid date.")
    return value


def _require_laboratory(db: Session, actor: User, laboratory_id: object) -> None:
    if (
        isinstance(laboratory_id, bool)
        or not isinstance(laboratory_id, int)
        or laboratory_id <= 0
    ):
        raise _invalid("laboratory_id must be a positive integer.")
    require_laboratory_access(
        db,
        actor,
        laboratory_id,
        catalog_view=False,
        hide_existence=True,
    )


def _asset_code_exists(
    db: Session,
    asset_code_key: str,
    *,
    exclude_id: int | None = None,
) -> bool:
    statement = select(Equipment.id).where(
        Equipment.asset_code_key == asset_code_key
    )
    if exclude_id is not None:
        statement = statement.where(Equipment.id != exclude_id)
    return db.scalar(statement.limit(1)) is not None


def _reagent_batch_exists(
    db: Session,
    laboratory_id: int,
    name_key: str,
    batch_number_key: str,
    *,
    exclude_id: int | None = None,
) -> bool:
    statement = select(Reagent.id).where(
        Reagent.laboratory_id == laboratory_id,
        Reagent.name_key == name_key,
        Reagent.batch_number_key == batch_number_key,
    )
    if exclude_id is not None:
        statement = statement.where(Reagent.id != exclude_id)
    return db.scalar(statement.limit(1)) is not None


def _translate_integrity_error(exc: IntegrityError) -> HTTPException | None:
    message = str(exc.orig).lower()
    if "equipment.asset_code_key" in message or "uq_equipment_asset_code_key" in message:
        return HTTPException(status_code=409, detail="Asset code already exists.")
    if (
        "unique constraint failed: equipment.asset_code" in message
        or (
            "ix_equipment_asset_code" in message
            and ("unique" in message or "duplicate" in message)
        )
    ):
        return HTTPException(status_code=409, detail="Asset code already exists.")
    if (
        "reagents.laboratory_id" in message
        and "reagents.name_key" in message
        and "reagents.batch_number_key" in message
    ) or "uq_reagents_lab_name_batch_keys" in message:
        return HTTPException(status_code=409, detail="Reagent batch already exists.")
    return None


@contextmanager
def _inventory_write(db: Session):
    try:
        yield
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        translated = _translate_integrity_error(exc)
        if translated is not None:
            raise translated from exc
        raise
    except Exception:
        db.rollback()
        raise


def create_equipment(
    db: Session,
    actor: User | None,
    *,
    laboratory_id: int,
    asset_code: str,
    name: str,
    brand_model: str | None = None,
    storage_location: str,
    condition: EquipmentCondition | str = EquipmentCondition.GOOD,
    operational_status: OperationalStatus | str = OperationalStatus.AVAILABLE,
) -> Equipment:
    resolved_actor = resolve_inventory_actor(db, actor)
    _require_laboratory(db, resolved_actor, laboratory_id)

    cleaned_asset_code = _asset_code(asset_code)
    cleaned_name = _required_text(name, "name", 200)
    cleaned_brand_model = _optional_text(brand_model, "brand_model", 150)
    cleaned_storage_location = _required_text(
        storage_location,
        "storage_location",
        150,
    )
    cleaned_condition = _enum_value(condition, EquipmentCondition, "condition")
    cleaned_status = _enum_value(
        operational_status,
        OperationalStatus,
        "operational_status",
    )

    if _asset_code_exists(db, cleaned_asset_code):
        raise HTTPException(status_code=409, detail="Asset code already exists.")

    equipment = Equipment(
        laboratory_id=laboratory_id,
        asset_code=cleaned_asset_code,
        name=cleaned_name,
        brand_model=cleaned_brand_model,
        storage_location=cleaned_storage_location,
        condition=cleaned_condition,
        operational_status=cleaned_status,
    )
    with _inventory_write(db):
        db.add(equipment)
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=equipment,
            action=InventoryAuditAction.CREATE,
        )
    return equipment


def update_equipment(
    db: Session,
    actor: User | None,
    equipment_id: int,
    *,
    asset_code: str | _UnsetType = UNSET,
    name: str | _UnsetType = UNSET,
    brand_model: str | None | _UnsetType = UNSET,
    storage_location: str | _UnsetType = UNSET,
    condition: EquipmentCondition | str | _UnsetType = UNSET,
    operational_status: OperationalStatus | str | _UnsetType = UNSET,
) -> Equipment:
    resolved_actor = resolve_inventory_actor(db, actor)
    equipment = get_scoped_equipment(db, resolved_actor, equipment_id)

    provided = (
        asset_code,
        name,
        brand_model,
        storage_location,
        condition,
        operational_status,
    )
    if all(value is UNSET for value in provided):
        raise _invalid("At least one editable field must be supplied.")
    if equipment.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")

    cleaned_asset_code = (
        _asset_code(asset_code) if asset_code is not UNSET else None
    )
    cleaned_name = _required_text(name, "name", 200) if name is not UNSET else None
    cleaned_brand_model = (
        _optional_text(brand_model, "brand_model", 150)
        if brand_model is not UNSET
        else UNSET
    )
    cleaned_storage_location = (
        _required_text(storage_location, "storage_location", 150)
        if storage_location is not UNSET
        else None
    )
    cleaned_condition = (
        _enum_value(condition, EquipmentCondition, "condition")
        if condition is not UNSET
        else None
    )
    cleaned_status = (
        _enum_value(operational_status, OperationalStatus, "operational_status")
        if operational_status is not UNSET
        else None
    )

    if cleaned_status is not None:
        evaluation = evaluate_equipment_status(db, equipment)
        if evaluation.is_constrained and cleaned_status != evaluation.derived_status:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Equipment operational status is controlled by open incidents, "
                    "active repairs, or manual restriction."
                ),
            )

    if (
        cleaned_asset_code is not None
        and _asset_code_exists(
            db,
            cleaned_asset_code,
            exclude_id=equipment.id,
        )
    ):
        raise HTTPException(status_code=409, detail="Asset code already exists.")

    before_values = serialize_inventory_snapshot(equipment)
    with _inventory_write(db):
        if cleaned_asset_code is not None:
            equipment.asset_code = cleaned_asset_code
        if cleaned_name is not None:
            equipment.name = cleaned_name
        if cleaned_brand_model is not UNSET:
            equipment.brand_model = cleaned_brand_model
        if cleaned_storage_location is not None:
            equipment.storage_location = cleaned_storage_location
        if cleaned_condition is not None:
            equipment.condition = cleaned_condition
        if cleaned_status is not None:
            equipment.operational_status = cleaned_status
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=equipment,
            action=InventoryAuditAction.UPDATE,
            before_values=before_values,
        )
    return equipment


def archive_equipment(
    db: Session,
    actor: User | None,
    equipment_id: int,
) -> Equipment:
    resolved_actor = resolve_inventory_actor(db, actor)
    equipment = get_scoped_equipment(db, resolved_actor, equipment_id)
    if equipment.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")

    now = datetime.now(timezone.utc)
    blocking_reservation_id = db.scalar(
        select(Reservation.id)
        .where(
            Reservation.equipment_id == equipment.id,
            or_(
                Reservation.status == ReservationStatus.PENDING.value,
                and_(
                    Reservation.status == ReservationStatus.APPROVED.value,
                    Reservation.end_time > now,
                ),
            ),
        )
        .limit(1)
    )
    if blocking_reservation_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Equipment has an active reservation.",
        )

    before_values = serialize_inventory_snapshot(equipment)
    with _inventory_write(db):
        equipment.archived_at = now
        equipment.archived_by_id = resolved_actor.id
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=equipment,
            action=InventoryAuditAction.ARCHIVE,
            before_values=before_values,
            occurred_at=now,
        )
    return equipment


def create_reagent(
    db: Session,
    actor: User | None,
    *,
    laboratory_id: int,
    name: str,
    batch_number: str,
    quantity: float,
    unit: ReagentUnit | str,
    min_threshold: float,
    storage_location: str,
    expiration_date: date,
) -> Reagent:
    resolved_actor = resolve_inventory_actor(db, actor)
    _require_laboratory(db, resolved_actor, laboratory_id)

    cleaned_name = _required_text(name, "name", 200)
    cleaned_batch_number = _required_text(batch_number, "batch_number", 100)
    cleaned_quantity = _finite_nonnegative(quantity, "quantity")
    cleaned_unit = _enum_value(unit, ReagentUnit, "unit")
    cleaned_min_threshold = _finite_nonnegative(min_threshold, "min_threshold")
    cleaned_storage_location = _required_text(
        storage_location,
        "storage_location",
        150,
    )
    cleaned_expiration_date = _expiration_date(expiration_date)

    name_key = normalize_inventory_text(cleaned_name)
    batch_number_key = normalize_inventory_text(cleaned_batch_number)
    if _reagent_batch_exists(
        db,
        laboratory_id,
        name_key,
        batch_number_key,
    ):
        raise HTTPException(status_code=409, detail="Reagent batch already exists.")

    reagent = Reagent(
        laboratory_id=laboratory_id,
        name=cleaned_name,
        batch_number=cleaned_batch_number,
        quantity=cleaned_quantity,
        unit=cleaned_unit,
        min_threshold=cleaned_min_threshold,
        storage_location=cleaned_storage_location,
        expiration_date=cleaned_expiration_date,
    )
    with _inventory_write(db):
        db.add(reagent)
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=reagent,
            action=InventoryAuditAction.CREATE,
        )
    return reagent


def update_reagent(
    db: Session,
    actor: User | None,
    reagent_id: int,
    *,
    name: str | _UnsetType = UNSET,
    batch_number: str | _UnsetType = UNSET,
    quantity: float | _UnsetType = UNSET,
    unit: ReagentUnit | str | _UnsetType = UNSET,
    min_threshold: float | _UnsetType = UNSET,
    storage_location: str | _UnsetType = UNSET,
    expiration_date: date | _UnsetType = UNSET,
) -> Reagent:
    resolved_actor = resolve_inventory_actor(db, actor)
    reagent = get_scoped_reagent(db, resolved_actor, reagent_id)

    provided = (
        name,
        batch_number,
        quantity,
        unit,
        min_threshold,
        storage_location,
        expiration_date,
    )
    if all(value is UNSET for value in provided):
        raise _invalid("At least one editable field must be supplied.")
    if reagent.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")

    cleaned_name = _required_text(name, "name", 200) if name is not UNSET else None
    cleaned_batch_number = (
        _required_text(batch_number, "batch_number", 100)
        if batch_number is not UNSET
        else None
    )
    cleaned_quantity = (
        _finite_nonnegative(quantity, "quantity") if quantity is not UNSET else None
    )
    cleaned_unit = (
        _enum_value(unit, ReagentUnit, "unit") if unit is not UNSET else None
    )
    cleaned_min_threshold = (
        _finite_nonnegative(min_threshold, "min_threshold")
        if min_threshold is not UNSET
        else None
    )
    cleaned_storage_location = (
        _required_text(storage_location, "storage_location", 150)
        if storage_location is not UNSET
        else None
    )
    cleaned_expiration_date = (
        _expiration_date(expiration_date) if expiration_date is not UNSET else None
    )

    final_name = cleaned_name if cleaned_name is not None else reagent.name
    final_batch_number = (
        cleaned_batch_number
        if cleaned_batch_number is not None
        else reagent.batch_number
    )
    if _reagent_batch_exists(
        db,
        reagent.laboratory_id,
        normalize_inventory_text(final_name),
        normalize_inventory_text(final_batch_number),
        exclude_id=reagent.id,
    ):
        raise HTTPException(status_code=409, detail="Reagent batch already exists.")

    before_values = serialize_inventory_snapshot(reagent)
    with _inventory_write(db):
        if cleaned_name is not None:
            reagent.name = cleaned_name
        if cleaned_batch_number is not None:
            reagent.batch_number = cleaned_batch_number
        if cleaned_quantity is not None:
            reagent.quantity = cleaned_quantity
        if cleaned_unit is not None:
            reagent.unit = cleaned_unit
        if cleaned_min_threshold is not None:
            reagent.min_threshold = cleaned_min_threshold
        if cleaned_storage_location is not None:
            reagent.storage_location = cleaned_storage_location
        if cleaned_expiration_date is not None:
            reagent.expiration_date = cleaned_expiration_date
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=reagent,
            action=InventoryAuditAction.UPDATE,
            before_values=before_values,
        )
    return reagent


def archive_reagent(
    db: Session,
    actor: User | None,
    reagent_id: int,
) -> Reagent:
    resolved_actor = resolve_inventory_actor(db, actor)
    reagent = get_scoped_reagent(db, resolved_actor, reagent_id)
    if reagent.archived_at is not None:
        raise HTTPException(status_code=409, detail="Record is already archived.")

    now = datetime.now(timezone.utc)
    before_values = serialize_inventory_snapshot(reagent)
    with _inventory_write(db):
        reagent.archived_at = now
        reagent.archived_by_id = resolved_actor.id
        db.flush()
        record_inventory_audit(
            db,
            actor=resolved_actor,
            record=reagent,
            action=InventoryAuditAction.ARCHIVE,
            before_values=before_values,
            occurred_at=now,
        )
    return reagent
