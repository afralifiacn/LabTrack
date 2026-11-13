"""Insert fictional LabTrack demo data into an explicitly selected SQLite database.

Example::

    python seed_data.py --database-url 'sqlite:///./labtrack-demo.db'

Set LABTRACK_DEMO_PASSWORD in the process environment before running. The
configured password is never printed or stored in plaintext.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from enum import Enum
import os
from pathlib import Path
import re
import sys
from typing import Any

from sqlalchemy import CheckConstraint, Engine, create_engine, event, inspect, select, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.schema import UniqueConstraint

import app.models
from app.core.database import Base
from app.core.migrations import HEAD_REVISION, upgrade_database
from app.core.security import hash_password, verify_password
from app.models import (
    Equipment,
    EquipmentCondition,
    Laboratory,
    OperationalStatus,
    Reagent,
    ReagentUnit,
    User,
    UserLaboratory,
    UserRole,
)


DEMO_PASSWORD_ENV = "LABTRACK_DEMO_PASSWORD"
SEED_REFERENCE_DATE = date(2026, 11, 10)


class SeedError(RuntimeError):
    """Base error for safe seeder failures."""


class SeedSchemaError(SeedError):
    """The selected database is not empty or has an incompatible schema."""


class SeedConflictError(SeedError):
    """An existing natural-key record conflicts with the seed definition."""


LABORATORY_DATA = (
    {
        "code": "LAB-FARKLIN",
        "name": "Laboratorium Farmakologi – Farmasi Klinik",
        "room_location": "Gedung A, Lantai 2",
        "description": "Fictional teaching and research space for pharmacology and clinical pharmacy.",
    },
    {
        "code": "LAB-FARMASETIKA",
        "name": "Laboratorium Farmasetika dan Teknologi Farmasi",
        "room_location": "Gedung B, Lantai 1",
        "description": "Fictional space for dosage-form development and pharmaceutical technology.",
    },
    {
        "code": "LAB-SOSTIK",
        "name": "Laboratorium Farmasi Klinis dan Farmasi Sosial",
        "room_location": "Gedung B, Lantai 2",
        "description": "Fictional space for clinical pharmacy and social pharmacy teaching.",
    },
    {
        "code": "LAB-KFM",
        "name": "Laboratorium Kimia Farmasi-Medisinal dan Bioanalisis",
        "room_location": "Gedung C, Lantai 2",
        "description": "Fictional analytical chemistry and bioanalysis laboratory.",
    },
    {
        "code": "LAB-MIKRO",
        "name": "Laboratorium Mikrobiologi dan Bioteknologi Farmasi",
        "room_location": "Gedung D, Lantai 1",
        "description": "Fictional microbiology and pharmaceutical biotechnology laboratory.",
    },
    {
        "code": "LAB-FITOKIMIA",
        "name": "Laboratorium Fitokimia dan Farmakognosi",
        "room_location": "Gedung D, Lantai 2",
        "description": "Fictional laboratory for pharmacognosy and phytochemical analysis.",
    },
)

USER_DATA = (
    {
        "email": "admin@ui.ac.id",
        "name": "LabTrack Demo Administrator",
        "role": UserRole.ADMIN,
    },
    {
        "email": "laboran@ui.ac.id",
        "name": "LabTrack Demo Laboran",
        "role": UserRole.LAB_ASSISTANT,
    },
    {
        "email": "student@ui.ac.id",
        "name": "LabTrack Demo Student",
        "role": UserRole.STUDENT,
    },
    {
        "email": "researcher@ui.ac.id",
        "name": "LabTrack Demo Researcher",
        "role": UserRole.RESEARCHER,
    },
)

EQUIPMENT_DATA = (
    ("LAB-FARKLIN", "EQ-FARKLIN-001", "Benchtop Centrifuge", "Eppendorf 5810 R", "Centrifuge Bench", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-FARKLIN", "EQ-FARKLIN-002", "Digital Analytical Balance", "Mettler Toledo MS204S", "Preparation Room", EquipmentCondition.EXCELLENT, OperationalStatus.AVAILABLE, False),
    ("LAB-FARKLIN", "EQ-FARKLIN-003", "Animal Activity Monitoring System", "Any-Maze Demo AM-1", "Behavior Room 1", EquipmentCondition.FAIR, OperationalStatus.NEEDS_INSPECTION, False),
    ("LAB-FARMASETIKA", "EQ-FARMASETIKA-001", "Dissolution Tester", "Erweka DT 720", "Dissolution Room", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-FARMASETIKA", "EQ-FARMASETIKA-002", "Single-Punch Tablet Press", "Korsch EK 0", "Tableting Room", EquipmentCondition.FAIR, OperationalStatus.UNDER_MAINTENANCE, True),
    ("LAB-FARMASETIKA", "EQ-FARMASETIKA-003", "Stability Testing Chamber", "Memmert HPP110", "Stability Room", EquipmentCondition.EXCELLENT, OperationalStatus.AVAILABLE, False),
    ("LAB-SOSTIK", "EQ-SOSTIK-001", "Medication Storage Refrigerator", "Liebherr HMFvh 4001", "Simulation Pharmacy", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-SOSTIK", "EQ-SOSTIK-002", "Prescription Review Workstation", "LabTrack Demo Station 02", "Counselling Room", EquipmentCondition.EXCELLENT, OperationalStatus.AVAILABLE, False),
    ("LAB-SOSTIK", "EQ-SOSTIK-003", "Automated Dispensing Demonstrator", "BD Pyxis Demo Unit", "Simulation Pharmacy", EquipmentCondition.FAIR, OperationalStatus.NEEDS_INSPECTION, False),
    ("LAB-KFM", "EQ-KFM-001", "High-Performance Liquid Chromatograph", "Shimadzu Nexera-i", "Instrument Room 1", EquipmentCondition.EXCELLENT, OperationalStatus.AVAILABLE, False),
    ("LAB-KFM", "EQ-KFM-002", "UV-Visible Spectrophotometer", "Shimadzu UV-1800", "Instrument Room 2", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-KFM", "EQ-KFM-003", "Analytical Balance", "Sartorius Entris II", "Analytical Bench 3", EquipmentCondition.DAMAGED, OperationalStatus.OUT_OF_SERVICE, True),
    ("LAB-MIKRO", "EQ-MIKRO-001", "Class II Biosafety Cabinet", "Esco Airstream Gen 3", "Culture Room 1", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-MIKRO", "EQ-MIKRO-002", "Steam Sterilizer", "Tuttnauer 3870EA", "Autoclave Room", EquipmentCondition.FAIR, OperationalStatus.UNDER_MAINTENANCE, True),
    ("LAB-MIKRO", "EQ-MIKRO-003", "CO2 Incubator", "Thermo Scientific Heracell VIOS 160i", "Culture Room 2", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-FITOKIMIA", "EQ-FITOKIMIA-001", "Rotary Evaporator", "Buchi R-300", "Extraction Bench 1", EquipmentCondition.GOOD, OperationalStatus.AVAILABLE, False),
    ("LAB-FITOKIMIA", "EQ-FITOKIMIA-002", "Soxhlet Extraction Unit", "LabTech EV16", "Extraction Bench 2", EquipmentCondition.EXCELLENT, OperationalStatus.AVAILABLE, False),
    ("LAB-FITOKIMIA", "EQ-FITOKIMIA-003", "Herbal Material Grinder", "Retsch SM 100", "Sample Preparation Room", EquipmentCondition.FAIR, OperationalStatus.NEEDS_INSPECTION, False),
)

# Expiry values are offsets from the seeding date so alerts are demonstrable.
REAGENT_DATA = (
    ("LAB-FARKLIN", "Glucose Assay Reagent", "DEMO-FARKLIN-001", 120.0, ReagentUnit.ML, 50.0, "Reagent Cabinet A", 365),
    ("LAB-FARKLIN", "Phosphate Buffered Saline", "DEMO-FARKLIN-002", 2.0, ReagentUnit.L, 0.5, "Buffer Shelf 1", 14),
    ("LAB-FARKLIN", "Sodium Chloride Solution", "DEMO-FARKLIN-003", 2.0, ReagentUnit.L, 5.0, "Reagent Cabinet A", 240),
    ("LAB-FARMASETIKA", "Lactose Monohydrate", "DEMO-FARMASETIKA-001", 850.0, ReagentUnit.G, 200.0, "Excipient Cabinet 1", 420),
    ("LAB-FARMASETIKA", "Povidone K30", "DEMO-FARMASETIKA-002", 300.0, ReagentUnit.G, 100.0, "Excipient Cabinet 1", -30),
    ("LAB-FARMASETIKA", "Ethanol 70 Percent", "DEMO-FARMASETIKA-003", 3.0, ReagentUnit.L, 1.0, "Flammable Cabinet 2", 18),
    ("LAB-SOSTIK", "Glycerol", "DEMO-SOSTIK-001", 1.5, ReagentUnit.L, 0.5, "Liquid Reagent Shelf", 400),
    ("LAB-SOSTIK", "Isopropyl Alcohol Wipes", "DEMO-SOSTIK-002", 2.0, ReagentUnit.BOTTLE, 4.0, "Simulation Pharmacy Cabinet", 220),
    ("LAB-SOSTIK", "Oral Rehydration Demonstration Sachets", "DEMO-SOSTIK-003", 30.0, ReagentUnit.BOTTLE, 5.0, "Teaching Supplies Cabinet", 12),
    ("LAB-KFM", "Methanol HPLC Grade", "DEMO-KFM-001", 2.0, ReagentUnit.L, 0.5, "Flammable Cabinet 1", 380),
    ("LAB-KFM", "Acetonitrile HPLC Grade", "DEMO-KFM-002", 0.5, ReagentUnit.L, 1.0, "Flammable Cabinet 1", -45),
    ("LAB-KFM", "Phosphate Buffer Solution", "DEMO-KFM-003", 250.0, ReagentUnit.ML, 500.0, "Buffer Refrigerator", 10),
    ("LAB-MIKRO", "Nutrient Agar", "DEMO-MIKRO-001", 12.0, ReagentUnit.BOTTLE, 3.0, "Media Preparation Shelf", 365),
    ("LAB-MIKRO", "Crystal Violet Stain", "DEMO-MIKRO-002", 0.1, ReagentUnit.L, 0.25, "Stain Cabinet", 260),
    ("LAB-MIKRO", "Sterile Saline", "DEMO-MIKRO-003", 1.0, ReagentUnit.L, 0.25, "Sterile Supplies Shelf", -10),
    ("LAB-FITOKIMIA", "Silica Gel 60", "DEMO-FITOKIMIA-001", 5.0, ReagentUnit.KG, 1.0, "Adsorbent Cabinet", 420),
    ("LAB-FITOKIMIA", "Ethanol 96 Percent", "DEMO-FITOKIMIA-002", 1.5, ReagentUnit.L, 1.0, "Flammable Cabinet 3", -1),
    ("LAB-FITOKIMIA", "Quercetin Reference Standard", "DEMO-FITOKIMIA-003", 20.0, ReagentUnit.G, 5.0, "Standards Refrigerator", 20),
)


def create_seed_engine(database_url: str) -> Engine:
    """Create a SQLite engine after validating the explicit target URL."""
    try:
        url = make_url(database_url)
    except Exception as exc:
        raise SeedError("The target database URL is invalid.") from exc

    if url.drivername.split("+")[0] != "sqlite":
        raise SeedError("The seeder supports explicit SQLite database URLs only.")
    if not url.database:
        raise SeedError("A SQLite database path or :memory: target is required.")

    _assert_safe_database_path(url.database)
    database_path = url.database

    connect_args: dict[str, Any] = {"timeout": 30}
    if database_path == ":memory:":
        connect_args["check_same_thread"] = False
    engine = create_engine(url, connect_args=connect_args, echo=False)

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(engine, "begin")
    def begin_immediate(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def _assert_safe_database_path(database_path: str) -> None:
    if database_path.startswith("file:"):
        database_path = database_path[5:].split("?", maxsplit=1)[0]
    if database_path != ":memory:" and Path(database_path).expanduser().resolve().name.lower() == "labtrack.db":
        raise SeedError("Refusing to target the protected development database filename labtrack.db.")


def _declared_type(type_: Any, dialect: Any) -> str:
    return str(type_.compile(dialect=dialect)).strip().upper()


def _normalized_sql(expression: str) -> str:
    return re.sub(r'[\s()`"\[\]]+', "", expression).lower()


def _schema_mismatches(connection: Connection) -> list[str]:
    inspector = inspect(connection)
    expected_names = set(Base.metadata.tables)
    actual_names = set(inspector.get_table_names()) - {"alembic_version"}
    mismatches: list[str] = []

    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        extra = sorted(actual_names - expected_names)
        mismatches.append(f"table set differs (missing={missing}, extra={extra})")
        return mismatches

    for table_name, table in Base.metadata.tables.items():
        actual_columns = {column["name"]: column for column in inspector.get_columns(table_name)}
        expected_columns = {column.name: column for column in table.columns}
        if set(actual_columns) != set(expected_columns):
            mismatches.append(f"{table_name}: column names differ")
            continue

        expected_pk = tuple(column.name for column in table.primary_key.columns)
        actual_pk = tuple(inspector.get_pk_constraint(table_name).get("constrained_columns") or ())
        if actual_pk != expected_pk:
            mismatches.append(f"{table_name}: primary-key columns or order differ")

        for column_name, expected in expected_columns.items():
            actual = actual_columns[column_name]
            if (
                _declared_type(expected.type, connection.dialect)
                != _declared_type(actual["type"], connection.dialect)
                or expected.nullable != actual["nullable"]
            ):
                mismatches.append(f"{table_name}.{column_name}: declared type or nullability differs")

        autoincrement_column = table.autoincrement_column
        if autoincrement_column is not None:
            table_sql = connection.scalar(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
                {"name": table_name},
            ) or ""
            has_descending_primary_key = re.search(
                r"PRIMARY\s+KEY\s+DESC|PRIMARY\s+KEY\s*\([^)]*\bDESC\b",
                table_sql,
                re.IGNORECASE,
            )
            if (
                _declared_type(
                    actual_columns[autoincrement_column.name]["type"],
                    connection.dialect,
                )
                != "INTEGER"
                or actual_pk != (autoincrement_column.name,)
                or "WITHOUT ROWID" in table_sql.upper()
                or has_descending_primary_key
            ):
                mismatches.append(f"{table_name}: INTEGER PRIMARY KEY rowid behavior differs")

        expected_foreign_keys = {
            (
                tuple(fk.parent.name for fk in constraint.elements),
                constraint.elements[0].column.table.name,
                tuple(fk.column.name for fk in constraint.elements),
                (constraint.elements[0].ondelete or "").upper(),
            )
            for constraint in table.foreign_key_constraints
        }
        actual_foreign_keys = {
            (
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                tuple(fk["referred_columns"]),
                (fk.get("options", {}).get("ondelete") or "").upper(),
            )
            for fk in inspector.get_foreign_keys(table_name)
        }
        if expected_foreign_keys != actual_foreign_keys:
            mismatches.append(f"{table_name}: foreign keys or delete actions differ")

        expected_unique_constraints = {
            tuple(column.name for column in constraint.columns)
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        actual_unique_constraints = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(table_name)
        }
        if expected_unique_constraints != actual_unique_constraints:
            mismatches.append(f"{table_name}: unique constraints differ")

        expected_indexes = {
            (index.name, tuple(column.name for column in index.columns), bool(index.unique))
            for index in table.indexes
        }
        actual_indexes = {
            (index["name"], tuple(index["column_names"]), bool(index["unique"]))
            for index in inspector.get_indexes(table_name)
        }
        if expected_indexes != actual_indexes:
            mismatches.append(f"{table_name}: indexes differ")

        expected_checks = {
            _normalized_sql(str(constraint.sqltext))
            for constraint in table.constraints
            if isinstance(constraint, CheckConstraint)
        }
        actual_checks = {
            _normalized_sql(constraint["sqltext"])
            for constraint in inspector.get_check_constraints(table_name)
        }
        if expected_checks != actual_checks:
            mismatches.append(f"{table_name}: check constraints differ")

    expected_triggers = {
        "trg_inventory_audits_prevent_update",
        "trg_inventory_audits_prevent_replace",
        "trg_inventory_audits_prevent_delete",
    }
    actual_triggers = {
        name
        for name, in connection.execute(
            text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
        ).all()
    }
    if actual_triggers != expected_triggers:
        mismatches.append("inventory audit immutability triggers differ")

    return mismatches


def _assert_schema_compatible(connection: Connection) -> bool:
    objects = connection.exec_driver_sql(
        "SELECT type, name FROM sqlite_master "
        "WHERE type IN ('table', 'view', 'trigger') AND name NOT LIKE 'sqlite_%'"
    ).all()
    if not objects:
        raise SeedSchemaError("Schema initialization must complete through Alembic before seeding.")

    object_names = {name for _object_type, name in objects}
    allowed_triggers = {
        "trg_inventory_audits_prevent_update",
        "trg_inventory_audits_prevent_replace",
        "trg_inventory_audits_prevent_delete",
    }
    unexpected_objects = [
        f"{object_type} {name}"
        for object_type, name in objects
        if (object_type == "trigger" and name not in allowed_triggers)
        or object_type not in {"table", "trigger"}
    ]
    if unexpected_objects:
        raise SeedSchemaError(
            "The target contains unsupported schema objects; refusing to seed: "
            + ", ".join(unexpected_objects)
        )

    mismatches = _schema_mismatches(connection)
    if mismatches:
        details = "; ".join(mismatches)
        raise SeedSchemaError(
            "The target already contains tables that do not match the current LabTrack model schema "
            f"({details}). No schema changes or seed writes were made. Run the read-only migration "
            "preflight, explicitly adopt a verified pre-Alembic baseline if applicable, and upgrade "
            "through Alembic."
        )

    if "alembic_version" not in object_names:
        raise SeedSchemaError(
            "The target has an unversioned schema. Run the read-only migration preflight and use an "
            "explicit baseline stamp only after it passes; the seeder will not stamp existing data."
        )
    revisions = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    if revisions != [HEAD_REVISION]:
        raise SeedSchemaError(
            f"The target must be upgraded to Alembic revision {HEAD_REVISION} before seeding."
        )
    return False


def _initialize_empty_schema(engine: Engine) -> None:
    with engine.connect() as connection:
        objects = connection.exec_driver_sql(
            "SELECT name FROM sqlite_master "
            "WHERE type IN ('table', 'view', 'trigger') AND name NOT LIKE 'sqlite_%'"
        ).all()
    if objects:
        return

    with engine.connect() as connection:
        upgrade_database(connection)


def _enum_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _record_conflict(model: type, key: dict[str, Any], field: str) -> SeedConflictError:
    identity = ", ".join(f"{name}={value!r}" for name, value in key.items())
    return SeedConflictError(
        f"Conflicting existing {model.__name__} for natural key ({identity}): {field} differs."
    )


def _insert_or_validate(
    session: Session,
    model: type,
    key: dict[str, Any],
    values: dict[str, Any],
    compare_fields: tuple[str, ...],
    counts: dict[str, dict[str, int]],
) -> Any:
    record = session.scalar(select(model).filter_by(**key))
    if record is None:
        record = model(**values)
        session.add(record)
        session.flush()
        counts[model.__tablename__]["inserted"] += 1
        return record

    for field in compare_fields:
        if _enum_value(getattr(record, field)) != _enum_value(values[field]):
            raise _record_conflict(model, key, field)
    counts[model.__tablename__]["existing"] += 1
    return record


def _empty_counts() -> dict[str, dict[str, int]]:
    return {
        table_name: {"inserted": 0, "existing": 0}
        for table_name in Base.metadata.tables
    }


def _seed_laboratories(
    session: Session,
    counts: dict[str, dict[str, int]],
) -> dict[str, Laboratory]:
    laboratories: dict[str, Laboratory] = {}
    for values in LABORATORY_DATA:
        lab = _insert_or_validate(
            session,
            Laboratory,
            {"code": values["code"]},
            values,
            ("name", "room_location", "description"),
            counts,
        )
        laboratories[lab.code] = lab
    return laboratories


def _seed_records(session: Session, demo_password: str) -> dict[str, dict[str, int]]:
    counts = _empty_counts()
    laboratories = _seed_laboratories(session, counts)

    users: dict[str, User] = {}
    for values in USER_DATA:
        key = {"email": values["email"]}
        user = session.scalar(select(User).filter_by(**key))
        if user is None:
            user = User(**values, password_hash=hash_password(demo_password))
            session.add(user)
            session.flush()
            counts[User.__tablename__]["inserted"] += 1
        else:
            for field in ("name", "role"):
                if _enum_value(getattr(user, field)) != _enum_value(values[field]):
                    raise _record_conflict(User, key, field)
            if not verify_password(demo_password, user.password_hash):
                raise _record_conflict(User, key, "configured demo password")
            counts[User.__tablename__]["existing"] += 1
        users[user.email] = user

    _seed_assignments_and_inventory(
        session,
        laboratories,
        users["laboran@ui.ac.id"],
        counts,
    )
    return counts


def _seed_assignments_and_inventory(
    session: Session,
    laboratories: dict[str, Laboratory],
    laboran: User,
    counts: dict[str, dict[str, int]],
) -> None:
    for lab in laboratories.values():
        values = {"user_id": laboran.id, "laboratory_id": lab.id}
        _insert_or_validate(
            session,
            UserLaboratory,
            values,
            values,
            (),
            counts,
        )

    for (
        lab_code,
        asset_code,
        name,
        brand_model,
        storage_location,
        condition,
        operational_status,
        is_manually_restricted,
    ) in EQUIPMENT_DATA:
        lab = laboratories[lab_code]
        values = {
            "laboratory_id": lab.id,
            "asset_code": asset_code,
            "name": name,
            "brand_model": brand_model,
            "storage_location": storage_location,
            "condition": condition,
            "operational_status": operational_status,
            "is_manually_restricted": is_manually_restricted,
        }
        _insert_or_validate(
            session,
            Equipment,
            {"asset_code": asset_code},
            values,
            (
                "laboratory_id",
                "name",
                "brand_model",
                "storage_location",
                "condition",
                "operational_status",
                "is_manually_restricted",
            ),
            counts,
        )

    for (
        lab_code,
        name,
        batch_number,
        quantity,
        unit,
        min_threshold,
        storage_location,
        days_to_expiry,
    ) in REAGENT_DATA:
        lab = laboratories[lab_code]
        values = {
            "laboratory_id": lab.id,
            "name": name,
            "batch_number": batch_number,
            "quantity": quantity,
            "unit": unit,
            "min_threshold": min_threshold,
            "storage_location": storage_location,
            "expiration_date": SEED_REFERENCE_DATE + timedelta(days=days_to_expiry),
        }
        _insert_or_validate(
            session,
            Reagent,
            {"laboratory_id": lab.id, "batch_number": batch_number},
            values,
            (
                "name",
                "quantity",
                "unit",
                "min_threshold",
                "storage_location",
                "expiration_date",
            ),
            counts,
        )


def seed_database(engine: Engine, demo_password: str) -> dict[str, dict[str, int]]:
    """Seed one explicitly supplied engine in a single serialized transaction."""
    if engine.dialect.name != "sqlite":
        raise SeedError("The seeder supports SQLite engines only.")
    database_path = engine.url.database
    if database_path:
        _assert_safe_database_path(database_path)
    password_bytes = demo_password.encode("utf-8")
    if not password_bytes or len(password_bytes) > 72:
        raise SeedError("The configured demo password must be 1 to 72 UTF-8 bytes.")

    _initialize_empty_schema(engine)
    with engine.begin() as connection:
        _assert_schema_compatible(connection)
        with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
            with session.begin():
                counts = _seed_records(session, demo_password)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Insert fictional LabTrack demo records into a chosen SQLite database.")
    parser.add_argument(
        "--database-url",
        required=True,
        help="Explicit SQLite URL, for example sqlite:///./labtrack-demo.db",
    )
    args = parser.parse_args(argv)
    demo_password = os.environ.get(DEMO_PASSWORD_ENV)
    if not demo_password:
        parser.error(f"Set {DEMO_PASSWORD_ENV} in the process environment; passwords are not accepted as CLI arguments.")

    engine: Engine | None = None
    try:
        engine = create_seed_engine(args.database_url)
        counts = seed_database(engine, demo_password)
    except SeedError as exc:
        print(f"Seeding aborted: {exc}", file=sys.stderr)
        return 1
    except IntegrityError:
        print(
            "Seeding aborted: database integrity constraint failed. No seed changes were committed.",
            file=sys.stderr,
        )
        return 1
    except OperationalError:
        print(
            "Seeding aborted: database is unavailable or locked. No seed changes were committed.",
            file=sys.stderr,
        )
        return 1
    except SQLAlchemyError as exc:
        error_type = type(exc).__name__
        print(
            f"Seeding aborted: database operation failed ({error_type}). No seed changes were committed.",
            file=sys.stderr,
        )
        return 1
    except ValueError:
        print(
            "Seeding aborted: invalid seed configuration. No seed changes were committed.",
            file=sys.stderr,
        )
        return 1
    finally:
        if engine is not None:
            engine.dispose()

    print("LabTrack seed complete.")
    for table_name, result in counts.items():
        if result["inserted"] or result["existing"]:
            print(f"{table_name}: inserted={result['inserted']}, already_present={result['existing']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())