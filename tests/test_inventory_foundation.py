import json
import unittest
from datetime import date

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.autogenerate import compare_metadata
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import create_database_engine
from app.core.migrations import PROJECT_ROOT, upgrade_database
from app.models import (
    Equipment,
    EquipmentCondition,
    InventoryAudit,
    InventoryAuditAction,
    Laboratory,
    OperationalStatus,
    Reagent,
    ReagentUnit,
    User,
    UserRole,
)
from app.models.normalization import normalize_asset_code, normalize_inventory_text
from app.services.inventory_audit import serialize_inventory_snapshot
from migrations.legacy_schema import LEGACY_METADATA
from scripts.preflight_inventory_migration import preflight_connection
from seed_data import _schema_mismatches


BASELINE_REVISION = "0001_pre_alembic_baseline"
HEAD_REVISION = "0002_sprint3c_inventory"


def _run_migration(engine, revision: str, *, downgrade: bool = False) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        if downgrade:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)


class InventoryMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_database_engine("sqlite:///:memory:")

    def tearDown(self) -> None:
        self.engine.dispose()

    def _insert_legacy_records(self, *, duplicate_keys: bool = False) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO laboratories "
                    "(id, name, code, room_location, created_at) "
                    "VALUES (1, 'Legacy Lab', 'LAB-LEGACY', 'Room 1', "
                    "'2026-11-10 00:00:00')"
                )
            )
            if duplicate_keys:
                connection.execute(
                    text(
                        "INSERT INTO reagents "
                        "(id, laboratory_id, name, batch_number, quantity, unit, min_threshold, "
                        "storage_location, expiration_date, created_at) "
                        "VALUES (2, 1, 'aspirin', 'lot-SS', 2.0, 'g', 1.0, 'Cabinet 2', "
                        "'2027-01-02', '2026-11-10 00:00:00')"
                    )
                )
            connection.execute(
                text(
                    "INSERT INTO users "
                    "(id, name, email, password_hash, role, created_at) "
                    "VALUES (1, 'Legacy Admin', 'legacy@example.test', 'hash', 'ADMIN', "
                    "'2026-11-10 00:00:00')"
                )
            )
            codes = ("EQ-LEGACY-1", "eq-legacy-1") if duplicate_keys else (" eq-μ-1 ",)
            for record_id, asset_code in enumerate(codes, start=1):
                connection.execute(
                    text(
                        "INSERT INTO equipment "
                        "(id, laboratory_id, asset_code, name, storage_location, condition, "
                        "operational_status, is_manually_restricted, created_at) "
                        "VALUES (:id, 1, :asset_code, 'Legacy instrument', 'Bench 1', 'GOOD', "
                        "'AVAILABLE', 0, '2026-11-10 00:00:00')"
                    ),
                    {"id": record_id, "asset_code": asset_code},
                )
            connection.execute(
                text(
                    "INSERT INTO reagents "
                    "(id, laboratory_id, name, batch_number, quantity, unit, min_threshold, "
                    "storage_location, expiration_date, created_at) "
                    "VALUES (1, 1, ' Ａspirin ', ' LOT-ß ', 4.0, 'g', 1.0, 'Cabinet 1', "
                    "'2027-01-01', '2026-11-10 00:00:00')"
                )
            )

    def test_baseline_revision_matches_frozen_pre_sprint3c_schema(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        with self.engine.connect() as connection:
            inspector = inspect(connection)
            self.assertEqual(
                set(inspector.get_table_names()) - {"alembic_version"},
                set(LEGACY_METADATA.tables),
            )
            differences = compare_metadata(
                MigrationContext.configure(connection),
                LEGACY_METADATA,
            )
            self.assertEqual(differences, [])
            self.assertNotIn("inventory_audits", inspector.get_table_names())
            self.assertNotIn("asset_code_key", {
                column["name"] for column in inspector.get_columns("equipment")
            })

    def test_preflight_is_read_only_and_detects_normalized_collisions(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        self._insert_legacy_records(duplicate_keys=True)
        with self.engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))

        writes: list[str] = []

        def capture_statement(_conn, _cursor, statement, _parameters, _context, _many):
            keyword = statement.lstrip().split(maxsplit=1)[0].upper()
            if keyword in {"INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "REPLACE"}:
                writes.append(statement)

        from sqlalchemy import event

        event.listen(self.engine, "before_cursor_execute", capture_statement)
        try:
            with self.engine.connect() as connection:
                before = connection.execute(
                    text("SELECT id, asset_code FROM equipment ORDER BY id")
                ).all()
                issues = preflight_connection(connection)
                after = connection.execute(
                    text("SELECT id, asset_code FROM equipment ORDER BY id")
                ).all()
        finally:
            event.remove(self.engine, "before_cursor_execute", capture_statement)

        self.assertEqual(before, after)
        self.assertEqual(writes, [])
        self.assertTrue(any("Equipment asset-code collision" in issue for issue in issues))
        self.assertTrue(any("Reagent batch collision" in issue for issue in issues))

    def test_preflight_accepts_clean_legacy_schema_without_writes(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        with self.engine.begin() as connection:
            connection.execute(text("DROP TABLE alembic_version"))
        with self.engine.connect() as connection:
            self.assertEqual(preflight_connection(connection), [])

    def test_revision_two_backfills_keys_and_preserves_legacy_inventory(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        self._insert_legacy_records()
        _run_migration(self.engine, "head")

        with Session(self.engine) as session:
            equipment = session.get(Equipment, 1)
            reagent = session.get(Reagent, 1)
            self.assertIsNotNone(equipment)
            self.assertIsNotNone(reagent)
            self.assertEqual(equipment.asset_code, " eq-μ-1 ")
            self.assertEqual(equipment.asset_code_key, normalize_asset_code(" eq-μ-1 "))
            self.assertIsNone(equipment.archived_at)
            self.assertIsNone(equipment.archived_by_id)
            self.assertEqual(reagent.name_key, normalize_inventory_text(" Ａspirin "))
            self.assertEqual(reagent.batch_number_key, normalize_inventory_text(" LOT-ß "))
            self.assertEqual(reagent.quantity, 4.0)
            self.assertEqual(reagent.unit, ReagentUnit.G.value)
            self.assertIsNone(reagent.archived_at)

    def test_head_schema_matches_seeder_compatibility_contract(self) -> None:
        _run_migration(self.engine, "head")
        with self.engine.connect() as connection:
            self.assertEqual(_schema_mismatches(connection), [])

    def test_migration_rejects_collisions_before_schema_changes(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        self._insert_legacy_records(duplicate_keys=True)

        with self.assertRaisesRegex(RuntimeError, "asset-code collision"):
            _run_migration(self.engine, "head")

        with self.engine.connect() as connection:
            column_names = {
                column["name"] for column in inspect(connection).get_columns("equipment")
            }
            self.assertNotIn("asset_code_key", column_names)
            self.assertNotIn("name_key", {
                column["name"] for column in inspect(connection).get_columns("reagents")
            })
            self.assertEqual(
                connection.scalar(text("SELECT version_num FROM alembic_version")),
                BASELINE_REVISION,
            )

    def test_migration_rejects_invalid_quantities_before_schema_changes(self) -> None:
        _run_migration(self.engine, BASELINE_REVISION)
        self._insert_legacy_records()
        with self.engine.begin() as connection:
            connection.execute(text("UPDATE reagents SET min_threshold = -1 WHERE id = 1"))

        with self.assertRaisesRegex(RuntimeError, "non-finite or negative"):
            _run_migration(self.engine, "head")
        with self.engine.connect() as connection:
            self.assertNotIn(
                "name_key",
                {column["name"] for column in inspect(connection).get_columns("reagents")},
            )

    def test_audit_integrity_and_downgrade_safety(self) -> None:
        _run_migration(self.engine, "head")
        with Session(self.engine) as session:
            lab = Laboratory(name="Audit Lab", code="LAB-AUDIT", room_location="Room 1")
            user = User(
                name="Audit Actor",
                email="audit@example.test",
                password_hash="not-a-real-hash",
                role=UserRole.ADMIN.value,
            )
            session.add_all([lab, user])
            session.flush()
            equipment = Equipment(
                laboratory_id=lab.id,
                asset_code=" audit-01 ",
                name="Instrument",
                storage_location="Bench 1",
                condition=EquipmentCondition.GOOD.value,
                operational_status=OperationalStatus.AVAILABLE.value,
            )
            session.add(equipment)
            session.flush()
            audit = InventoryAudit(
                equipment_id=equipment.id,
                actor_id=user.id,
                action=InventoryAuditAction.CREATE.value,
                after_values=serialize_inventory_snapshot(equipment),
            )
            session.add(audit)
            session.commit()
            audit_id = audit.id
            equipment_id = equipment.id
            actor_id = user.id

        replace_statements = (
            "INSERT OR REPLACE INTO inventory_audits "
            "(id, equipment_id, actor_id, action, occurred_at, before_values, after_values) "
            "VALUES (:id, :equipment_id, :actor_id, 'CREATE', "
            "'2026-11-10 00:00:00', NULL, '{\"asset_code\":\"replaced\"}')",
            "REPLACE INTO inventory_audits "
            "(id, equipment_id, actor_id, action, occurred_at, before_values, after_values) "
            "VALUES (:id, :equipment_id, :actor_id, 'CREATE', "
            "'2026-11-10 00:00:00', NULL, '{\"asset_code\":\"replaced\"}')",
        )
        for statement in replace_statements:
            with self.subTest(statement=statement[:20]):
                with self.engine.begin() as connection:
                    with self.assertRaises(IntegrityError):
                        connection.execute(
                            text(statement),
                            {
                                "id": audit_id,
                                "equipment_id": equipment_id,
                                "actor_id": actor_id,
                            },
                        )

        with self.engine.begin() as connection:
            with self.assertRaises(IntegrityError):
                connection.execute(
                    text("UPDATE inventory_audits SET action = 'UPDATE' WHERE id = :id"),
                    {"id": audit_id},
                )
            with self.assertRaises(IntegrityError):
                connection.execute(
                    text("DELETE FROM inventory_audits WHERE id = :id"),
                    {"id": audit_id},
                )
        with self.assertRaisesRegex(RuntimeError, "audit or archive history exists"):
            _run_migration(self.engine, BASELINE_REVISION, downgrade=True)

        with Session(self.engine) as session:
            stored = session.scalar(select(InventoryAudit).where(InventoryAudit.id == audit_id))
            snapshot = json.loads(stored.after_values)
            self.assertEqual(snapshot["asset_code"], "AUDIT-01")
            self.assertNotIn("password_hash", snapshot)

    def test_audit_snapshot_requirements_match_each_action(self) -> None:
        _run_migration(self.engine, "head")
        with Session(self.engine) as session:
            lab = Laboratory(name="Snapshot Lab", code="LAB-SNAPSHOT", room_location="Room 1")
            user = User(
                name="Snapshot Actor",
                email="snapshot@example.test",
                password_hash="not-a-real-hash",
                role=UserRole.ADMIN.value,
            )
            session.add_all([lab, user])
            session.flush()
            equipment = Equipment(
                laboratory_id=lab.id,
                asset_code="EQ-SNAPSHOT-1",
                name="Instrument",
                storage_location="Bench 1",
            )
            session.add(equipment)
            session.commit()
            equipment_id = equipment.id
            actor_id = user.id

        snapshot_cases = (
            ("CREATE", None, '{"after":true}', True),
            ("UPDATE", '{"before":true}', '{"after":true}', True),
            ("ARCHIVE", '{"before":true}', '{"after":true}', True),
            ("CREATE", None, None, False),
            ("CREATE", '{"before":true}', '{"after":true}', False),
            ("UPDATE", None, '{"after":true}', False),
            ("UPDATE", '{"before":true}', None, False),
            ("ARCHIVE", None, '{"after":true}', False),
            ("ARCHIVE", '{"before":true}', None, False),
        )
        for index, (action, before_values, after_values, valid) in enumerate(snapshot_cases):
            with self.subTest(action=action, before=before_values, after=after_values):
                with Session(self.engine) as session:
                    session.add(
                        InventoryAudit(
                            equipment_id=equipment_id,
                            actor_id=actor_id,
                            action=action,
                            before_values=before_values,
                            after_values=after_values,
                        )
                    )
                    if valid:
                        session.commit()
                    else:
                        with self.assertRaises(IntegrityError):
                            session.commit()
                        session.rollback()

    def test_empty_upgrade_can_downgrade_on_disposable_database(self) -> None:
        _run_migration(self.engine, "head")
        _run_migration(self.engine, BASELINE_REVISION, downgrade=True)
        with self.engine.connect() as connection:
            tables = set(inspect(connection).get_table_names()) - {"alembic_version"}
            self.assertEqual(tables, set(LEGACY_METADATA.tables))


class InventoryModelTests(unittest.TestCase):
    def test_normalization_and_audit_snapshot_are_deterministic(self) -> None:
        engine = create_database_engine("sqlite:///:memory:")
        try:
            from app.core.database import Base

            Base.metadata.create_all(engine)
            with Session(engine) as session:
                lab = Laboratory(name="Model Lab", code="LAB-MODEL", room_location="Room 1")
                user = User(
                    name="Model Actor",
                    email="model@example.test",
                    password_hash="not-a-real-hash",
                    role=UserRole.ADMIN.value,
                )
                session.add_all([lab, user])
                session.flush()
                equipment = Equipment(
                    laboratory_id=lab.id,
                    asset_code="  eq-ß-01 ",
                    name="Instrument",
                    storage_location="Bench 1",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                )
                reagent = Reagent(
                    laboratory_id=lab.id,
                    name=" Ａspirin ",
                    batch_number=" LOT-ß ",
                    quantity=2.0,
                    unit=ReagentUnit.G.value,
                    min_threshold=1.0,
                    storage_location="Cabinet 1",
                    expiration_date=date(2027, 1, 1),
                )
                session.add_all([equipment, reagent])
                session.flush()
                self.assertEqual(equipment.asset_code_key, "EQ-SS-01")
                self.assertEqual(equipment.asset_code, "EQ-SS-01")
                self.assertEqual(reagent.name_key, "aspirin")
                self.assertEqual(reagent.batch_number_key, "lot-ss")
                equipment.asset_code = "  eq-ß-02 "
                reagent.name = " Ａspirin updated "
                session.flush()
                self.assertEqual(equipment.asset_code, "EQ-SS-02")
                self.assertEqual(equipment.asset_code_key, "EQ-SS-02")
                self.assertEqual(reagent.name_key, "aspirin updated")
                equipment.asset_code_key = "STALE-EQUIPMENT-KEY"
                reagent.name_key = "stale-name-key"
                session.flush()
                self.assertEqual(equipment.asset_code_key, "EQ-SS-02")
                self.assertEqual(reagent.name_key, "aspirin updated")
                reagent.batch_number = " LOT-ß-2 "
                session.flush()
                self.assertEqual(reagent.batch_number_key, "lot-ss-2")
                first = serialize_inventory_snapshot(reagent)
                second = serialize_inventory_snapshot(reagent)
                self.assertEqual(first, second)
                self.assertNotIn("password_hash", first)
        finally:
            engine.dispose()

    def test_reagent_stale_batch_key_is_recalculated_on_orm_update(self) -> None:
        engine = create_database_engine("sqlite:///:memory:")
        try:
            from app.core.database import Base

            Base.metadata.create_all(engine)
            display_batch_number = " LOT-ß-007 "
            with Session(engine) as session:
                lab = Laboratory(name="Batch Key Lab", code="LAB-BATCH-KEY", room_location="Room 1")
                session.add(lab)
                session.flush()
                reagent = Reagent(
                    laboratory_id=lab.id,
                    name="Reference Buffer",
                    batch_number=display_batch_number,
                    quantity=2.0,
                    unit=ReagentUnit.ML.value,
                    min_threshold=1.0,
                    storage_location="Cabinet 1",
                    expiration_date=date(2027, 1, 1),
                )
                session.add(reagent)
                session.commit()

                reagent.batch_number_key = "INTENTIONALLY-STALE"
                session.flush()

                self.assertEqual(reagent.batch_number, display_batch_number)
                self.assertEqual(
                    reagent.batch_number_key,
                    normalize_inventory_text(display_batch_number),
                )
        finally:
            engine.dispose()

    def test_model_constraints_enforce_normalized_keys_and_archive_pairing(self) -> None:
        engine = create_database_engine("sqlite:///:memory:")
        try:
            from app.core.database import Base

            Base.metadata.create_all(engine)
            with Session(engine) as session:
                lab = Laboratory(name="Constraint Lab", code="LAB-CONSTRAINT", room_location="Room 1")
                user = User(
                    name="Constraint Actor",
                    email="constraint@example.test",
                    password_hash="not-a-real-hash",
                    role=UserRole.ADMIN.value,
                )
                session.add_all([lab, user])
                session.commit()

                first_equipment = Equipment(
                    laboratory_id=lab.id,
                    asset_code="eq-key-1",
                    name="Instrument",
                    storage_location="Bench 1",
                )
                session.add(first_equipment)
                session.commit()
                session.add(
                    Equipment(
                        laboratory_id=lab.id,
                        asset_code=" EQ-KEY-1 ",
                        name="Duplicate instrument",
                        storage_location="Bench 2",
                    )
                )
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()

                session.add(
                    Reagent(
                        laboratory_id=lab.id,
                        name="Buffer A",
                        batch_number="Lot-1",
                        quantity=2.0,
                        unit=ReagentUnit.ML.value,
                        min_threshold=1.0,
                        storage_location="Cabinet 1",
                        expiration_date=date(2027, 1, 1),
                    )
                )
                session.commit()
                session.add(
                    Reagent(
                        laboratory_id=lab.id,
                        name=" buffer a ",
                        batch_number="LOT-1",
                        quantity=2.0,
                        unit=ReagentUnit.ML.value,
                        min_threshold=1.0,
                        storage_location="Cabinet 2",
                        expiration_date=date(2027, 1, 2),
                    )
                )
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()

                session.add(
                    Reagent(
                        laboratory_id=lab.id,
                        name="Buffer B",
                        batch_number="Lot-2",
                        quantity=-1.0,
                        unit=ReagentUnit.ML.value,
                        min_threshold=0.0,
                        storage_location="Cabinet 1",
                        expiration_date=date(2027, 1, 1),
                    )
                )
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()

                session.add(
                    Reagent(
                        laboratory_id=lab.id,
                        name="Buffer Infinity",
                        batch_number="Lot-3",
                        quantity=float("inf"),
                        unit=ReagentUnit.ML.value,
                        min_threshold=0.0,
                        storage_location="Cabinet 1",
                        expiration_date=date(2027, 1, 1),
                    )
                )
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()

                session.add(
                    Equipment(
                        laboratory_id=lab.id,
                        asset_code="EQ-ARCHIVE-1",
                        name="Invalid archive",
                        storage_location="Bench 3",
                        archived_by_id=user.id,
                    )
                )
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()
        finally:
            engine.dispose()