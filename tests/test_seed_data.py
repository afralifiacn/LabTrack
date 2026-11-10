from datetime import date
import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from sqlalchemy import BigInteger, event, func, inspect, MetaData, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import Base
from app.core.migrations import upgrade_database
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
from seed_data import (
    LABORATORY_DATA,
    SEED_REFERENCE_DATE,
    SeedConflictError,
    SeedError,
    SeedSchemaError,
    create_seed_engine,
    main,
    seed_database,
)
import seed_data


TEST_DEMO_PASSWORD = "local-test-password-not-for-use"
EXPECTED_LAB_CODES = {
    "LAB-FARKLIN",
    "LAB-FARMASETIKA",
    "LAB-SOSTIK",
    "LAB-KFM",
    "LAB-MIKRO",
    "LAB-FITOKIMIA",
}
EXPECTED_DEMO_EMAILS = {
    "admin@ui.ac.id",
    "laboran@ui.ac.id",
    "student@ui.ac.id",
    "researcher@ui.ac.id",
}


class SeedDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_seed_engine("sqlite:///:memory:")

    def tearDown(self) -> None:
        self.engine.dispose()

    def upgrade_schema(self) -> None:
        with self.engine.connect() as connection:
            upgrade_database(connection)

    def test_seed_populates_expected_demo_records(self) -> None:
        counts = seed_database(self.engine, TEST_DEMO_PASSWORD)
        self.assertEqual(counts["laboratories"]["inserted"], 6)
        self.assertEqual(counts["users"]["inserted"], 4)
        self.assertEqual(counts["user_laboratories"]["inserted"], 6)
        self.assertEqual(counts["equipment"]["inserted"], 18)
        self.assertEqual(counts["reagents"]["inserted"], 18)

        with Session(self.engine) as session:
            laboratories = session.scalars(select(Laboratory)).all()
            users = session.scalars(select(User)).all()
            assignments = session.scalars(select(UserLaboratory)).all()
            equipment = session.scalars(select(Equipment)).all()
            reagents = session.scalars(select(Reagent)).all()

            self.assertEqual({lab.code for lab in laboratories}, EXPECTED_LAB_CODES)
            self.assertEqual(
                {lab.code: lab.name for lab in laboratories},
                {lab["code"]: lab["name"] for lab in LABORATORY_DATA},
            )
            self.assertEqual({user.email for user in users}, EXPECTED_DEMO_EMAILS)
            expected_roles = {
                "admin@ui.ac.id": UserRole.ADMIN.value,
                "laboran@ui.ac.id": UserRole.LAB_ASSISTANT.value,
                "student@ui.ac.id": UserRole.STUDENT.value,
                "researcher@ui.ac.id": UserRole.RESEARCHER.value,
            }
            self.assertEqual({user.email: user.role for user in users}, expected_roles)
            self.assertEqual(len(assignments), 6)
            laboran_id = next(user.id for user in users if user.email == "laboran@ui.ac.id")
            self.assertEqual(
                {assignment.laboratory_id for assignment in assignments},
                {lab.id for lab in laboratories},
            )
            self.assertEqual({assignment.user_id for assignment in assignments}, {laboran_id})

            asset_codes = [item.asset_code for item in equipment]
            self.assertEqual(len(asset_codes), len(set(asset_codes)))
            self.assertEqual(len(equipment), 18)
            self.assertTrue(
                {item.condition for item in equipment}
                <= {condition.value for condition in EquipmentCondition}
            )
            self.assertTrue(
                {item.operational_status for item in equipment}
                <= {status.value for status in OperationalStatus}
            )
            self.assertGreaterEqual(len({item.condition for item in equipment}), 3)
            self.assertGreaterEqual(len({item.operational_status for item in equipment}), 3)

            self.assertEqual(len(reagents), 18)
            self.assertTrue(all(item.quantity >= 0 for item in reagents))
            self.assertTrue(all(item.min_threshold >= 0 for item in reagents))
            self.assertTrue(
                {item.unit for item in reagents}
                <= {unit.value for unit in ReagentUnit}
            )
            self.assertTrue(all(isinstance(item.expiration_date, date) for item in reagents))
            self.assertTrue(any(item.is_low_stock for item in reagents))
            expiry_offsets = [
                (item.expiration_date - SEED_REFERENCE_DATE).days
                for item in reagents
            ]
            self.assertTrue(any(offset < 0 for offset in expiry_offsets))
            self.assertTrue(any(0 <= offset <= 30 for offset in expiry_offsets))
            self.assertTrue(any(offset > 30 for offset in expiry_offsets))
            self.assertTrue(
                any(
                    not item.is_low_stock
                    and (item.expiration_date - SEED_REFERENCE_DATE).days > 30
                    for item in reagents
                )
            )

            self.assertEqual(len(users), 4)
            for user in users:
                self.assertNotEqual(user.password_hash, TEST_DEMO_PASSWORD)
                self.assertTrue(user.password_hash.startswith("$2"))
                self.assertTrue(verify_password(TEST_DEMO_PASSWORD, user.password_hash))

    def test_password_helpers_hash_and_verify_without_plaintext_storage(self) -> None:
        stored_hash = hash_password(TEST_DEMO_PASSWORD)
        self.assertNotEqual(stored_hash, TEST_DEMO_PASSWORD)
        self.assertTrue(verify_password(TEST_DEMO_PASSWORD, stored_hash))
        self.assertFalse(verify_password("incorrect-password", stored_hash))
        self.assertFalse(verify_password(TEST_DEMO_PASSWORD, "not-a-hash"))

    def test_running_twice_is_insert_only_and_idempotent(self) -> None:
        first_counts = seed_database(self.engine, TEST_DEMO_PASSWORD)
        first_counts_by_table = {
            table: first_counts[table]["inserted"]
            for table in ("laboratories", "users", "user_laboratories", "equipment", "reagents")
        }

        second_counts = seed_database(self.engine, TEST_DEMO_PASSWORD)
        for table, count in first_counts_by_table.items():
            self.assertEqual(second_counts[table]["inserted"], 0)
            self.assertEqual(second_counts[table]["existing"], count)

    def test_unrelated_records_remain_unchanged(self) -> None:
        self.upgrade_schema()
        with Session(self.engine) as session:
            unrelated = Laboratory(
                name="Unrelated Existing Laboratory",
                code="LAB-EXTERNAL",
                room_location="Existing Room",
                description="Must remain unchanged",
            )
            session.add(unrelated)
            session.commit()
            unrelated_id = unrelated.id

        seed_database(self.engine, TEST_DEMO_PASSWORD)
        seed_database(self.engine, TEST_DEMO_PASSWORD)
        with Session(self.engine) as session:
            unrelated = session.get(Laboratory, unrelated_id)
            self.assertIsNotNone(unrelated)
            self.assertEqual(unrelated.name, "Unrelated Existing Laboratory")
            self.assertEqual(unrelated.room_location, "Existing Room")
            self.assertEqual(unrelated.description, "Must remain unchanged")

    def test_conflict_rolls_back_seed_writes_and_preserves_existing_row(self) -> None:
        self.upgrade_schema()
        with Session(self.engine) as session:
            conflicting_lab = Laboratory(
                name="Unexpected Existing Name",
                code="LAB-FARMASETIKA",
                room_location="Existing Room",
            )
            session.add(conflicting_lab)
            session.commit()
            conflict_id = conflicting_lab.id

        with self.assertRaises(SeedConflictError):
            seed_database(self.engine, TEST_DEMO_PASSWORD)

        with Session(self.engine) as session:
            labs = session.scalars(select(Laboratory)).all()
            self.assertEqual(len(labs), 1)
            self.assertEqual(labs[0].id, conflict_id)
            self.assertEqual(labs[0].name, "Unexpected Existing Name")
            self.assertEqual(session.scalar(select(func.count()).select_from(User)), 0)
            self.assertEqual(session.scalar(select(func.count()).select_from(Equipment)), 0)
            self.assertEqual(session.scalar(select(func.count()).select_from(Reagent)), 0)

    def test_partial_schema_is_rejected_without_changes(self) -> None:
        with self.engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE users (id INTEGER PRIMARY KEY)")

        with self.assertRaises(SeedSchemaError):
            seed_database(self.engine, TEST_DEMO_PASSWORD)

        with self.engine.connect() as connection:
            self.assertEqual(inspect(connection).get_table_names(), ["users"])
            self.assertEqual(
                [column["name"] for column in inspect(connection).get_columns("users")],
                ["id"],
            )

    def test_existing_compatible_schema_is_accepted(self) -> None:
        self.upgrade_schema()
        counts = seed_database(self.engine, TEST_DEMO_PASSWORD)
        self.assertEqual(counts["laboratories"]["inserted"], 6)

    def test_bigint_primary_key_schema_is_rejected_unchanged(self) -> None:
        test_metadata = MetaData()
        for table in Base.metadata.sorted_tables:
            table.to_metadata(test_metadata)
        test_metadata.tables["users"].c.id.type = BigInteger()
        test_metadata.create_all(self.engine)

        with self.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO users "
                    "(id, name, email, password_hash, role, created_at) "
                    "VALUES (17, 'Existing User', 'existing@example.test', 'stored-hash', "
                    "'STUDENT', '2026-11-10 00:00:00')"
                )
            )
            schema_before = connection.execute(
                text(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                )
            ).all()

        with self.assertRaisesRegex(SeedSchemaError, "declared type|INTEGER PRIMARY KEY"):
            seed_database(self.engine, TEST_DEMO_PASSWORD)

        with self.engine.connect() as connection:
            schema_after = connection.execute(
                text(
                    "SELECT type, name, sql FROM sqlite_master "
                    "WHERE type IN ('table', 'index') AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY type, name"
                )
            ).all()
            self.assertEqual(schema_after, schema_before)
            self.assertEqual(
                connection.scalar(text("SELECT COUNT(*) FROM users WHERE id = 17")),
                1,
            )
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM laboratories")), 0)

    def test_empty_database_is_migrated_before_seed_transaction(self) -> None:
        with patch("seed_data._seed_records", side_effect=RuntimeError("injected seed failure")):
            with self.assertRaisesRegex(RuntimeError, "injected seed failure"):
                seed_database(self.engine, TEST_DEMO_PASSWORD)

        with self.engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            self.assertEqual(
                tables,
                set(Base.metadata.tables) | {"alembic_version"},
            )
            self.assertEqual(
                connection.scalar(text("SELECT COUNT(*) FROM laboratories")),
                0,
            )

    def test_cli_database_error_output_never_contains_password_or_hash(self) -> None:
        password = "cli-test-password-that-must-not-be-printed"
        hashes: list[str] = []
        original_hash_password = seed_data.hash_password

        def capture_hash(value: str) -> str:
            password_hash = original_hash_password(value)
            hashes.append(password_hash)
            return password_hash

        def fail_on_user_insert(
            _connection,
            _cursor,
            statement: str,
            parameters,
            _context,
            _executemany,
        ) -> None:
            if statement.lstrip().upper().startswith("INSERT INTO USERS"):
                raise IntegrityError(statement, parameters, RuntimeError("synthetic database failure"))

        event.listen(self.engine, "before_cursor_execute", fail_on_user_insert)
        output = io.StringIO()
        try:
            with (
                patch.dict(os.environ, {"LABTRACK_DEMO_PASSWORD": password}),
                patch("seed_data.create_seed_engine", return_value=self.engine),
                patch("seed_data.hash_password", side_effect=capture_hash),
                redirect_stdout(output),
                redirect_stderr(output),
            ):
                result = main(["--database-url", "sqlite:///:memory:"])
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_on_user_insert)

        self.assertEqual(result, 1)
        self.assertTrue(hashes)
        self.assertIn("integrity constraint failed", output.getvalue())
        self.assertNotIn(password, output.getvalue())
        for password_hash in hashes:
            self.assertNotIn(password_hash, output.getvalue())

    def test_protected_development_database_filename_is_refused(self) -> None:
        with self.assertRaisesRegex(SeedError, "protected development database"):
            create_seed_engine("sqlite:///./labtrack.db")

    def test_all_ten_models_remain_registered_and_schema_is_functional(self) -> None:
        expected = {
            "laboratories",
            "users",
            "user_laboratories",
            "equipment",
            "reagents",
            "reservations",
            "equipment_incidents",
            "incident_logs",
            "repair_proposals",
            "inventory_audits",
        }
        self.assertEqual(set(Base.metadata.tables), expected)
        seed_database(self.engine, TEST_DEMO_PASSWORD)
        with self.engine.connect() as connection:
            self.assertEqual(
                set(inspect(connection).get_table_names()),
                expected | {"alembic_version"},
            )


if __name__ == "__main__":
    unittest.main()