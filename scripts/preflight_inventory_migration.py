"""Read-only validation for adopting a pre-Alembic LabTrack SQLite database."""

from __future__ import annotations

import argparse
from datetime import date
import math
from pathlib import Path
import sys
from urllib.parse import quote
import unicodedata

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.engine import Connection, URL
from sqlalchemy.pool import NullPool

from app.models.enums import EquipmentCondition, OperationalStatus, ReagentUnit
from migrations.legacy_schema import LEGACY_METADATA


LEGACY_REVISION = "0001_pre_alembic_baseline"


def _asset_code_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().upper()


def _text_key(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _normalized_sql(value: str) -> str:
    return "".join(value.lower().split()).replace('"', "").replace("`", "")


def preflight_connection(connection: Connection) -> list[str]:
    """Return compatibility findings without issuing any write statements."""
    issues: list[str] = []
    inspector = inspect(connection)
    expected_tables = set(LEGACY_METADATA.tables)
    actual_tables = set(inspector.get_table_names())
    actual_tables.discard("alembic_version")
    if actual_tables != expected_tables:
        issues.append(
            "Legacy table set mismatch: "
            f"missing={sorted(expected_tables - actual_tables)}, "
            f"extra={sorted(actual_tables - expected_tables)}."
        )
        return issues

    objects = connection.execute(
        text(
            "SELECT type, name FROM sqlite_master "
            "WHERE type IN ('view', 'trigger') AND name NOT LIKE 'sqlite_%'"
        )
    ).all()
    if objects:
        issues.append("Legacy schema contains views or triggers not defined by the baseline.")
    if "alembic_version" in inspector.get_table_names():
        issues.append("Database is already Alembic-versioned; this legacy adoption preflight does not apply.")

    migration_context = MigrationContext.configure(connection, opts={"compare_type": True})
    schema_differences = compare_metadata(migration_context, LEGACY_METADATA)
    if schema_differences:
        issues.append(f"Legacy schema differs from revision 0001: {schema_differences!r}.")
        return issues

    reservation_checks = {
        _normalized_sql(item["sqltext"])
        for item in inspector.get_check_constraints("reservations")
    }
    if reservation_checks != {_normalized_sql("end_time > start_time")}:
        issues.append("reservations check constraints differ from the pre-Sprint-3C baseline.")

    foreign_key_violations = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
    if foreign_key_violations:
        issues.append(f"Foreign-key violations exist: {foreign_key_violations!r}.")

    asset_owners: dict[str, int] = {}
    equipment_rows = connection.execute(
        text(
            "SELECT id, asset_code, name, storage_location, condition, operational_status "
            "FROM equipment"
        )
    ).mappings()
    for row in equipment_rows:
        asset_code = (row["asset_code"] or "").strip()
        asset_key = _asset_code_key(row["asset_code"] or "")
        if not asset_key or len(asset_code) > 50:
            issues.append(f"Equipment {row['id']} has a blank or oversized asset code.")
        elif asset_key in asset_owners:
            issues.append(
                f"Equipment asset-code collision after normalization: "
                f"records {asset_owners[asset_key]} and {row['id']}."
            )
        else:
            asset_owners[asset_key] = row["id"]
        name = (row["name"] or "").strip()
        location = (row["storage_location"] or "").strip()
        if not name or len(name) > 200 or not location or len(location) > 150:
            issues.append(f"Equipment {row['id']} has a blank required name or storage location.")
        if row["condition"] not in {item.value for item in EquipmentCondition}:
            issues.append(f"Equipment {row['id']} has an unsupported physical condition.")
        if row["operational_status"] not in {item.value for item in OperationalStatus}:
            issues.append(f"Equipment {row['id']} has an unsupported operational status.")

    reagent_owners: dict[tuple[int, str, str], int] = {}
    reagent_rows = connection.execute(
        text(
            "SELECT id, laboratory_id, name, batch_number, quantity, min_threshold, "
            "unit, storage_location, expiration_date FROM reagents"
        )
    ).mappings()
    for row in reagent_rows:
        name = (row["name"] or "").strip()
        batch_number = (row["batch_number"] or "").strip()
        storage_location = (row["storage_location"] or "").strip()
        name_key = _text_key(name)
        batch_key = _text_key(batch_number)
        if not name_key or not batch_key:
            issues.append(f"Reagent {row['id']} has a blank name or batch number.")
        if len(name) > 200 or len(batch_number) > 100 or not storage_location or len(storage_location) > 150:
            issues.append(f"Reagent {row['id']} has an oversized or blank required field.")
        natural_key = (row["laboratory_id"], name_key, batch_key)
        if name_key and batch_key and natural_key in reagent_owners:
            issues.append(
                "Reagent batch collision after normalization: "
                f"records {reagent_owners[natural_key]} and {row['id']}."
            )
        elif name_key and batch_key:
            reagent_owners[natural_key] = row["id"]
        for field, value in (
            ("quantity", row["quantity"]),
            ("minimum threshold", row["min_threshold"]),
        ):
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                issues.append(f"Reagent {row['id']} has an invalid {field}.")
        if row["unit"] not in {item.value for item in ReagentUnit}:
            issues.append(f"Reagent {row['id']} has an unsupported measurement unit.")
        try:
            date.fromisoformat(str(row["expiration_date"]))
        except (TypeError, ValueError):
            issues.append(f"Reagent {row['id']} has an invalid expiration date.")

    return issues


def _read_only_url(database_url: str) -> URL:
    from sqlalchemy.engine import make_url

    parsed = make_url(database_url)
    if parsed.get_backend_name() != "sqlite" or not parsed.database:
        raise ValueError("Preflight requires an explicit SQLite file URL.")
    if parsed.database == ":memory:":
        raise ValueError("CLI preflight requires an existing SQLite file; tests use connections directly.")
    database_path = Path(parsed.database).expanduser().resolve(strict=True)
    database_uri = f"file:{quote(str(database_path), safe='/')}"
    return URL.create(
        "sqlite+pysqlite",
        database=database_uri,
        query={"mode": "ro", "uri": "true"},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only preflight for an existing pre-Alembic LabTrack database."
    )
    parser.add_argument("--database-url", required=True, help="Explicit SQLite file URL.")
    args = parser.parse_args(argv)
    engine = None
    try:
        engine = create_engine(_read_only_url(args.database_url), poolclass=NullPool)
        with engine.connect() as connection:
            issues = preflight_connection(connection)
    except (OSError, ValueError, SQLAlchemyError) as exc:
        print(f"Preflight could not inspect the requested database read-only: {exc}", file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            engine.dispose()

    if issues:
        print("Preflight failed; no data was modified:")
        for issue in issues:
            print(f"- {issue}")
        return 1
    print(
        "Preflight passed: schema and inventory data match the legacy baseline. "
        f"No changes were made. Explicitly stamp {LEGACY_REVISION} before upgrading."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())