import inspect
import json
import math
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine
from app.models import (
    Equipment,
    EquipmentCondition,
    EquipmentIncident,
    IncidentStatus,
    InventoryAudit,
    InventoryAuditAction,
    Laboratory,
    OperationalStatus,
    Reagent,
    ReagentUnit,
    Reservation,
    ReservationStatus,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.authorization import (
    get_scoped_equipment,
    get_scoped_reagent,
    resolve_inventory_actor,
    scope_equipment_query,
    scope_reagent_query,
)
from app.services.inventory import (
    UNSET,
    _translate_integrity_error,
    archive_equipment,
    archive_reagent,
    create_equipment,
    create_reagent,
    update_equipment,
    update_reagent,
)


class InventoryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_database_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)

        lab_a = Laboratory(name="Lab A", code="LAB-A", room_location="A")
        lab_b = Laboratory(name="Lab B", code="LAB-B", room_location="B")
        self.session.add_all([lab_a, lab_b])
        self.session.flush()

        roles = {
            "admin": UserRole.ADMIN,
            "laboran": UserRole.LAB_ASSISTANT,
            "unassigned_laboran": UserRole.LAB_ASSISTANT,
            "student": UserRole.STUDENT,
            "researcher": UserRole.RESEARCHER,
            "invalid_role": "ROOT",
        }
        users = {
            key: User(
                name=key,
                email=f"{key}@inventory.test",
                password_hash="not-used-by-inventory-tests",
                role=role,
            )
            for key, role in roles.items()
        }
        self.session.add_all(users.values())
        self.session.flush()
        self.session.add(
            UserLaboratory(
                user_id=users["laboran"].id,
                laboratory_id=lab_a.id,
            )
        )
        self.session.commit()

        self.lab_a_id = lab_a.id
        self.lab_b_id = lab_b.id
        self.user_ids = {key: user.id for key, user in users.items()}

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def actor(self, key: str) -> User:
        return self.session.get(User, self.user_ids[key])

    def make_equipment(
        self,
        *,
        code: str = "EQ-BASE-1",
        name: str = "Base Equipment",
        manual_restriction: bool = False,
        laboratory_id: int | None = None,
    ) -> int:
        equipment = Equipment(
            laboratory_id=laboratory_id or self.lab_a_id,
            asset_code=code,
            name=name,
            storage_location="Bench",
            is_manually_restricted=manual_restriction,
        )
        self.session.add(equipment)
        self.session.flush()
        equipment_id = equipment.id
        self.session.commit()
        return equipment_id

    def make_reagent(
        self,
        *,
        name: str = "Buffer A",
        batch_number: str = "LOT-1",
        laboratory_id: int | None = None,
    ) -> int:
        reagent = Reagent(
            laboratory_id=laboratory_id or self.lab_a_id,
            name=name,
            batch_number=batch_number,
            quantity=2.0,
            unit=ReagentUnit.ML.value,
            min_threshold=1.0,
            storage_location="Cabinet",
            expiration_date=date(2027, 1, 1),
        )
        self.session.add(reagent)
        self.session.flush()
        reagent_id = reagent.id
        self.session.commit()
        return reagent_id

    def make_reservation(
        self,
        equipment_id: int,
        status: ReservationStatus,
        *,
        start_time: datetime,
        end_time: datetime,
    ) -> None:
        self.session.add(
            Reservation(
                equipment_id=equipment_id,
                user_id=self.user_ids["student"],
                start_time=start_time,
                end_time=end_time,
                purpose="Inventory archive test",
                status=status.value,
            )
        )
        self.session.commit()

    def make_incident(self, equipment_id: int) -> int:
        incident = EquipmentIncident(
            equipment_id=equipment_id,
            laboratory_id=self.lab_a_id,
            reported_by_id=self.user_ids["student"],
            incident_date=datetime.now(timezone.utc),
            description="Open incident",
            status=IncidentStatus.REPORTED.value,
        )
        self.session.add(incident)
        self.session.flush()
        incident_id = incident.id
        self.session.commit()
        return incident_id

    def audit_rows(self) -> list[InventoryAudit]:
        return list(self.session.scalars(select(InventoryAudit).order_by(InventoryAudit.id)))

    def audit_count(self) -> int:
        return self.session.scalar(select(func.count()).select_from(InventoryAudit))

    def test_create_equipment_normalizes_and_audits(self) -> None:
        equipment = create_equipment(
            self.session,
            self.actor("admin"),
            laboratory_id=self.lab_a_id,
            asset_code=" eq-ß-01 ",
            name=" UV-Vis ",
            brand_model="  ",
            storage_location=" Bench 1 ",
            condition=EquipmentCondition.EXCELLENT,
            operational_status=OperationalStatus.NEEDS_INSPECTION,
        )
        equipment_id = equipment.id

        self.assertEqual(equipment.asset_code, "EQ-SS-01")
        self.assertEqual(equipment.asset_code_key, "EQ-SS-01")
        self.assertEqual(equipment.name, "UV-Vis")
        self.assertIsNone(equipment.brand_model)
        self.assertEqual(equipment.storage_location, "Bench 1")
        self.assertEqual(equipment.condition, EquipmentCondition.EXCELLENT.value)
        self.assertEqual(
            equipment.operational_status,
            OperationalStatus.NEEDS_INSPECTION.value,
        )
        self.assertIs(equipment.is_manually_restricted, False)

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.CREATE.value)
        self.assertEqual(audits[0].equipment_id, equipment_id)
        self.assertEqual(audits[0].actor_id, self.user_ids["admin"])
        self.assertIsNone(audits[0].before_values)
        snapshot = json.loads(audits[0].after_values)
        self.assertEqual(snapshot["asset_code"], "EQ-SS-01")
        self.assertEqual(snapshot["name"], "UV-Vis")

        with Session(self.engine) as other_session:
            self.assertIsNotNone(other_session.get(Equipment, equipment_id))

    def test_update_equipment_supports_partial_fields_and_preserves_restriction(self) -> None:
        equipment_id = self.make_equipment(
            code="EQ-UPD-1",
            name="Original",
            manual_restriction=True,
        )
        original = self.session.get(Equipment, equipment_id)
        original_laboratory_id = original.laboratory_id

        updated = update_equipment(
            self.session,
            self.actor("admin"),
            equipment_id,
            name="Updated",
            brand_model=None,
            asset_code=" eq-upd-1-new ",
        )

        self.assertEqual(updated.name, "Updated")
        self.assertIsNone(updated.brand_model)
        self.assertEqual(updated.asset_code, "EQ-UPD-1-NEW")
        self.assertEqual(updated.laboratory_id, original_laboratory_id)
        self.assertIs(updated.is_manually_restricted, True)
        self.assertEqual(updated.storage_location, "Bench")

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.UPDATE.value)
        before = json.loads(audits[0].before_values)
        after = json.loads(audits[0].after_values)
        self.assertEqual(before["name"], "Original")
        self.assertIsNone(before["brand_model"])
        self.assertEqual(after["name"], "Updated")
        self.assertIsNone(after["brand_model"])
        self.assertEqual(after["asset_code"], "EQ-UPD-1-NEW")

    def test_update_equipment_requires_at_least_one_editable_field(self) -> None:
        equipment_id = self.make_equipment(code="EQ-NOOP-1")

        with self.assertRaises(HTTPException) as context:
            update_equipment(self.session, self.actor("admin"), equipment_id)

        self.assertEqual(context.exception.status_code, 422)

    def test_update_equipment_rejects_none_for_required_fields(self) -> None:
        equipment_id = self.make_equipment(code="EQ-NONE-1")

        with self.assertRaises(HTTPException) as context:
            update_equipment(self.session, self.actor("admin"), equipment_id, name=None)

        self.assertEqual(context.exception.status_code, 422)

    def test_update_equipment_rejects_archived_records(self) -> None:
        equipment_id = self.make_equipment(code="EQ-UPD-ARCHIVED", name="Frozen")
        archive_equipment(self.session, self.actor("admin"), equipment_id)

        with self.assertRaises(HTTPException) as context:
            update_equipment(
                self.session,
                self.actor("admin"),
                equipment_id,
                name="Changed",
            )

        self.assertEqual(context.exception.status_code, 409)
        equipment = self.session.get(Equipment, equipment_id)
        self.assertEqual(equipment.name, "Frozen")
        self.assertEqual(equipment.archived_by_id, self.user_ids["admin"])
        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.ARCHIVE.value)

    def test_update_signatures_exclude_non_editable_fields(self) -> None:
        update_equipment_parameters = inspect.signature(update_equipment).parameters
        update_reagent_parameters = inspect.signature(update_reagent).parameters
        create_equipment_parameters = inspect.signature(create_equipment).parameters

        self.assertNotIn("laboratory_id", update_equipment_parameters)
        self.assertNotIn("is_manually_restricted", update_equipment_parameters)
        self.assertNotIn("laboratory_id", update_reagent_parameters)
        self.assertNotIn("is_manually_restricted", create_equipment_parameters)

    def test_archive_equipment_preserves_restriction_and_audits(self) -> None:
        equipment_id = self.make_equipment(
            code="EQ-ARCH-1",
            manual_restriction=True,
        )

        archived = archive_equipment(
            self.session,
            self.actor("admin"),
            equipment_id,
        )

        self.assertIsNotNone(archived.archived_at)
        self.assertIsNotNone(archived.archived_at.tzinfo)
        self.assertEqual(archived.archived_by_id, self.user_ids["admin"])
        self.assertIs(archived.is_manually_restricted, True)

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.ARCHIVE.value)
        self.assertEqual(audits[0].equipment_id, equipment_id)
        self.assertIsNotNone(audits[0].before_values)
        self.assertIsNotNone(audits[0].after_values)
        before = json.loads(audits[0].before_values)
        after = json.loads(audits[0].after_values)
        self.assertIsNone(before["archived_at"])
        self.assertIsNone(before["archived_by_id"])
        self.assertIsNotNone(after["archived_at"])
        self.assertEqual(after["archived_by_id"], self.user_ids["admin"])
        self.assertEqual(audits[0].occurred_at, archived.archived_at)

    def test_archive_equipment_blocks_any_pending_reservation_even_in_past(self) -> None:
        equipment_id = self.make_equipment(code="EQ-PENDING-PAST")
        now = datetime.now(timezone.utc)
        self.make_reservation(
            equipment_id,
            ReservationStatus.PENDING,
            start_time=now - timedelta(days=2),
            end_time=now - timedelta(days=1),
        )

        with self.assertRaises(HTTPException) as context:
            archive_equipment(self.session, self.actor("admin"), equipment_id)

        self.assertEqual(context.exception.status_code, 409)

    def test_archive_equipment_blocks_approved_future_and_ongoing_reservations(self) -> None:
        now = datetime.now(timezone.utc)

        future_equipment_id = self.make_equipment(code="EQ-APPROVED-FUTURE")
        self.make_reservation(
            future_equipment_id,
            ReservationStatus.APPROVED,
            start_time=now + timedelta(days=1),
            end_time=now + timedelta(days=1, hours=1),
        )
        with self.assertRaises(HTTPException) as future_context:
            archive_equipment(self.session, self.actor("admin"), future_equipment_id)
        self.assertEqual(future_context.exception.status_code, 409)

        ongoing_equipment_id = self.make_equipment(code="EQ-APPROVED-ONGOING")
        self.make_reservation(
            ongoing_equipment_id,
            ReservationStatus.APPROVED,
            start_time=now - timedelta(hours=1),
            end_time=now + timedelta(hours=1),
        )
        with self.assertRaises(HTTPException) as ongoing_context:
            archive_equipment(self.session, self.actor("admin"), ongoing_equipment_id)
        self.assertEqual(ongoing_context.exception.status_code, 409)

    def test_archive_equipment_allows_past_and_terminal_reservations(self) -> None:
        now = datetime.now(timezone.utc)
        cases = (
            (ReservationStatus.APPROVED, "EQ-PAST-APPROVED"),
            (ReservationStatus.COMPLETED, "EQ-COMPLETED"),
            (ReservationStatus.REJECTED, "EQ-REJECTED"),
            (ReservationStatus.CANCELLED, "EQ-CANCELLED"),
        )
        for status, code in cases:
            with self.subTest(status=status):
                equipment_id = self.make_equipment(code=code)
                self.make_reservation(
                    equipment_id,
                    status,
                    start_time=now - timedelta(days=2),
                    end_time=now - timedelta(days=1),
                )
                archived = archive_equipment(
                    self.session,
                    self.actor("admin"),
                    equipment_id,
                )
                self.assertIsNotNone(archived.archived_at)

    def test_archive_equipment_does_not_block_on_unresolved_incident(self) -> None:
        equipment_id = self.make_equipment(code="EQ-INCIDENT")
        incident_id = self.make_incident(equipment_id)

        archived = archive_equipment(self.session, self.actor("admin"), equipment_id)

        self.assertIsNotNone(archived.archived_at)
        self.assertIsNotNone(self.session.get(EquipmentIncident, incident_id))

    def test_archive_equipment_allows_terminal_reservations_with_future_windows(self) -> None:
        now = datetime.now(timezone.utc)
        for status in (
            ReservationStatus.COMPLETED,
            ReservationStatus.REJECTED,
            ReservationStatus.CANCELLED,
        ):
            with self.subTest(status=status):
                equipment_id = self.make_equipment(
                    code=f"EQ-{status.value}-FUTURE",
                )
                self.make_reservation(
                    equipment_id,
                    status,
                    start_time=now + timedelta(days=1),
                    end_time=now + timedelta(days=2),
                )
                archived = archive_equipment(
                    self.session,
                    self.actor("admin"),
                    equipment_id,
                )
                self.assertIsNotNone(archived.archived_at)

        boundary_equipment_id = self.make_equipment(code="EQ-APPROVED-JUST-PAST")
        self.make_reservation(
            boundary_equipment_id,
            ReservationStatus.APPROVED,
            start_time=now - timedelta(hours=2),
            end_time=now - timedelta(seconds=1),
        )
        archived = archive_equipment(
            self.session,
            self.actor("admin"),
            boundary_equipment_id,
        )
        self.assertIsNotNone(archived.archived_at)

    def test_archive_equipment_rejects_already_archived_records(self) -> None:
        equipment_id = self.make_equipment(code="EQ-ARCH-TWICE")
        archived = archive_equipment(
            self.session,
            self.actor("admin"),
            equipment_id,
        )
        original_archived_at = archived.archived_at

        with self.assertRaises(HTTPException) as context:
            archive_equipment(self.session, self.actor("admin"), equipment_id)

        self.assertEqual(context.exception.status_code, 409)
        equipment = self.session.get(Equipment, equipment_id)
        self.assertEqual(equipment.archived_at, original_archived_at)
        self.assertEqual(equipment.archived_by_id, self.user_ids["admin"])
        self.assertEqual(self.audit_count(), 1)

    def test_create_reagent_normalizes_and_audits(self) -> None:
        reagent = create_reagent(
            self.session,
            self.actor("admin"),
            laboratory_id=self.lab_a_id,
            name=" Ａspirin ",
            batch_number=" LOT-ß ",
            quantity=2.5,
            unit=ReagentUnit.G,
            min_threshold=1.0,
            storage_location=" Cabinet 1 ",
            expiration_date=date(2027, 1, 1),
        )
        reagent_id = reagent.id

        self.assertEqual(reagent.name, "Ａspirin")
        self.assertEqual(reagent.name_key, "aspirin")
        self.assertEqual(reagent.batch_number, "LOT-ß")
        self.assertEqual(reagent.batch_number_key, "lot-ss")
        self.assertEqual(reagent.quantity, 2.5)
        self.assertEqual(reagent.unit, ReagentUnit.G.value)
        self.assertEqual(reagent.storage_location, "Cabinet 1")

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.CREATE.value)
        self.assertEqual(audits[0].reagent_id, reagent_id)
        self.assertIsNone(audits[0].before_values)
        snapshot = json.loads(audits[0].after_values)
        self.assertEqual(snapshot["name_key"], "aspirin")
        self.assertEqual(snapshot["batch_number_key"], "lot-ss")

    def test_update_reagent_supports_partial_fields_and_preserves_laboratory(self) -> None:
        reagent_id = self.make_reagent(name="Buffer A", batch_number="LOT-1")
        original = self.session.get(Reagent, reagent_id)
        original_laboratory_id = original.laboratory_id

        updated = update_reagent(
            self.session,
            self.actor("admin"),
            reagent_id,
            name="Buffer B",
            quantity=3.0,
        )

        self.assertEqual(updated.name, "Buffer B")
        self.assertEqual(updated.batch_number, "LOT-1")
        self.assertEqual(updated.quantity, 3.0)
        self.assertEqual(updated.unit, ReagentUnit.ML.value)
        self.assertEqual(updated.laboratory_id, original_laboratory_id)

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.UPDATE.value)
        before = json.loads(audits[0].before_values)
        after = json.loads(audits[0].after_values)
        self.assertEqual(before["name"], "Buffer A")
        self.assertEqual(after["name"], "Buffer B")
        self.assertEqual(after["batch_number"], "LOT-1")

    def test_update_reagent_requires_at_least_one_editable_field(self) -> None:
        reagent_id = self.make_reagent()

        with self.assertRaises(HTTPException) as context:
            update_reagent(self.session, self.actor("admin"), reagent_id)

        self.assertEqual(context.exception.status_code, 422)

    def test_update_reagent_rejects_archived_records(self) -> None:
        reagent_id = self.make_reagent(
            name="Frozen Reagent",
            batch_number="LOT-UPD-ARCHIVED",
        )
        archive_reagent(self.session, self.actor("admin"), reagent_id)

        with self.assertRaises(HTTPException) as context:
            update_reagent(
                self.session,
                self.actor("admin"),
                reagent_id,
                name="Changed Reagent",
            )

        self.assertEqual(context.exception.status_code, 409)
        reagent = self.session.get(Reagent, reagent_id)
        self.assertEqual(reagent.name, "Frozen Reagent")
        self.assertEqual(reagent.archived_by_id, self.user_ids["admin"])
        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.ARCHIVE.value)

    def test_archive_reagent_sets_metadata_and_audits(self) -> None:
        reagent_id = self.make_reagent(name="Buffer Archive", batch_number="LOT-ARCH")

        archived = archive_reagent(self.session, self.actor("admin"), reagent_id)

        self.assertIsNotNone(archived.archived_at)
        self.assertIsNotNone(archived.archived_at.tzinfo)
        self.assertEqual(archived.archived_by_id, self.user_ids["admin"])

        audits = self.audit_rows()
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].action, InventoryAuditAction.ARCHIVE.value)
        self.assertEqual(audits[0].reagent_id, reagent_id)
        before = json.loads(audits[0].before_values)
        after = json.loads(audits[0].after_values)
        self.assertIsNone(before["archived_at"])
        self.assertIsNone(before["archived_by_id"])
        self.assertIsNotNone(after["archived_at"])
        self.assertEqual(after["archived_by_id"], self.user_ids["admin"])
        self.assertEqual(audits[0].occurred_at, archived.archived_at)

    def test_archive_reagent_rejects_already_archived_records(self) -> None:
        reagent_id = self.make_reagent(
            name="Buffer Twice",
            batch_number="LOT-ARCH-TWICE",
        )
        archived = archive_reagent(self.session, self.actor("admin"), reagent_id)
        original_archived_at = archived.archived_at

        with self.assertRaises(HTTPException) as context:
            archive_reagent(self.session, self.actor("admin"), reagent_id)

        self.assertEqual(context.exception.status_code, 409)
        reagent = self.session.get(Reagent, reagent_id)
        self.assertEqual(reagent.archived_at, original_archived_at)
        self.assertEqual(reagent.archived_by_id, self.user_ids["admin"])
        self.assertEqual(self.audit_count(), 1)

    def test_actor_resolution_rejects_missing_transient_missing_record_and_invalid_role(self) -> None:
        with self.assertRaises(HTTPException) as missing_context:
            resolve_inventory_actor(self.session, None)
        self.assertEqual(missing_context.exception.status_code, 401)

        transient = User(
            name="Transient",
            email="transient@inventory.test",
            password_hash="not-used",
            role=UserRole.ADMIN.value,
        )
        with self.assertRaises(HTTPException) as transient_context:
            resolve_inventory_actor(self.session, transient)
        self.assertEqual(transient_context.exception.status_code, 401)

        missing_record = User(
            id=999999,
            name="Missing",
            email="missing@inventory.test",
            password_hash="not-used",
            role=UserRole.ADMIN.value,
        )
        with self.assertRaises(HTTPException) as missing_record_context:
            resolve_inventory_actor(self.session, missing_record)
        self.assertEqual(missing_record_context.exception.status_code, 401)

        with self.assertRaises(HTTPException) as invalid_role_context:
            resolve_inventory_actor(self.session, self.actor("invalid_role"))
        self.assertEqual(invalid_role_context.exception.status_code, 401)

    def test_actor_resolution_ignores_forged_role_and_enforces_permission(self) -> None:
        forged = User(
            id=self.user_ids["student"],
            name="Forged Student",
            email="forged@inventory.test",
            password_hash="not-used",
            role=UserRole.ADMIN.value,
        )
        with Session(self.engine) as other_session:
            with self.assertRaises(HTTPException) as forged_context:
                resolve_inventory_actor(other_session, forged)
            self.assertEqual(forged_context.exception.status_code, 403)

        with self.assertRaises(HTTPException) as student_context:
            resolve_inventory_actor(self.session, self.actor("student"))
        self.assertEqual(student_context.exception.status_code, 403)

        resolved = resolve_inventory_actor(self.session, self.actor("laboran"))
        self.assertEqual(resolved.role, UserRole.LAB_ASSISTANT.value)

    def test_actor_resolution_reloads_attached_identity_map_role(self) -> None:
        student = self.actor("student")
        student.role = UserRole.ADMIN.value
        with self.session.no_autoflush:
            with self.assertRaises(HTTPException) as student_context:
                resolve_inventory_actor(self.session, student)
        self.assertEqual(student_context.exception.status_code, 403)
        self.assertEqual(student.role, UserRole.STUDENT.value)

        laboran = self.actor("laboran")
        laboran.role = UserRole.STUDENT.value
        with self.session.no_autoflush:
            resolved = resolve_inventory_actor(self.session, laboran)
        self.assertEqual(resolved.id, self.user_ids["laboran"])
        self.assertEqual(resolved.role, UserRole.LAB_ASSISTANT.value)

    def test_laboratory_scope_restricts_create_operations(self) -> None:
        with self.assertRaises(HTTPException) as out_of_scope_context:
            create_equipment(
                self.session,
                self.actor("laboran"),
                laboratory_id=self.lab_b_id,
                asset_code="EQ-OUT-1",
                name="Out of scope",
                storage_location="Bench",
            )
        self.assertEqual(out_of_scope_context.exception.status_code, 404)

        with self.assertRaises(HTTPException) as missing_lab_context:
            create_reagent(
                self.session,
                self.actor("admin"),
                laboratory_id=999999,
                name="Missing lab",
                batch_number="LOT-MISSING",
                quantity=1.0,
                unit=ReagentUnit.ML,
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            )
        self.assertEqual(missing_lab_context.exception.status_code, 404)

    def test_validation_errors_return_422(self) -> None:
        admin = self.actor("admin")
        cases = (
            lambda: create_equipment(
                self.session,
                admin,
                laboratory_id=self.lab_a_id,
                asset_code=" ",
                name="Name",
                storage_location="Bench",
            ),
            lambda: create_equipment(
                self.session,
                admin,
                laboratory_id=self.lab_a_id,
                asset_code="EQ-BAD-CONDITION",
                name="Name",
                storage_location="Bench",
                condition="BROKEN",
            ),
            lambda: create_reagent(
                self.session,
                admin,
                laboratory_id=self.lab_a_id,
                name="Bad Quantity",
                batch_number="LOT-BAD-QTY",
                quantity=-1.0,
                unit=ReagentUnit.ML,
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            ),
            lambda: create_reagent(
                self.session,
                admin,
                laboratory_id=self.lab_a_id,
                name="Bad Threshold",
                batch_number="LOT-BAD-THRESHOLD",
                quantity=1.0,
                unit=ReagentUnit.ML,
                min_threshold=math.inf,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            ),
            lambda: create_reagent(
                self.session,
                admin,
                laboratory_id=self.lab_a_id,
                name="Bad Unit",
                batch_number="LOT-BAD-UNIT",
                quantity=1.0,
                unit="ton",
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            ),
        )
        for operation in cases:
            with self.subTest(operation=operation):
                with self.assertRaises(HTTPException) as context:
                    operation()
                self.assertEqual(context.exception.status_code, 422)

    def test_extremely_large_integer_numeric_values_return_422(self) -> None:
        with self.assertRaises(HTTPException) as quantity_context:
            create_reagent(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                name="Huge Quantity",
                batch_number="LOT-HUGE-QUANTITY",
                quantity=10**400,
                unit=ReagentUnit.ML,
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            )
        self.assertEqual(quantity_context.exception.status_code, 422)

        with self.assertRaises(HTTPException) as threshold_context:
            create_reagent(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                name="Huge Threshold",
                batch_number="LOT-HUGE-THRESHOLD",
                quantity=1.0,
                unit=ReagentUnit.ML,
                min_threshold=10**400,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            )
        self.assertEqual(threshold_context.exception.status_code, 422)

    def test_duplicate_active_and_archived_identifiers_return_409(self) -> None:
        first_equipment_id = self.make_equipment(code="EQ-DUP-1")
        with self.assertRaises(HTTPException) as active_equipment_context:
            create_equipment(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                asset_code=" eq-dup-1 ",
                name="Duplicate",
                storage_location="Bench",
            )
        self.assertEqual(active_equipment_context.exception.status_code, 409)

        archive_equipment(self.session, self.actor("admin"), first_equipment_id)
        with self.assertRaises(HTTPException) as archived_equipment_context:
            create_equipment(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                asset_code="EQ-DUP-1",
                name="Archived duplicate",
                storage_location="Bench",
            )
        self.assertEqual(archived_equipment_context.exception.status_code, 409)

        reagent_id = self.make_reagent(name="Buffer Duplicate", batch_number="LOT-DUP")
        with self.assertRaises(HTTPException) as active_reagent_context:
            create_reagent(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                name=" buffer duplicate ",
                batch_number="lot-dup",
                quantity=1.0,
                unit=ReagentUnit.ML,
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            )
        self.assertEqual(active_reagent_context.exception.status_code, 409)

        archive_reagent(self.session, self.actor("admin"), reagent_id)
        with self.assertRaises(HTTPException) as archived_reagent_context:
            create_reagent(
                self.session,
                self.actor("admin"),
                laboratory_id=self.lab_a_id,
                name="Buffer Duplicate",
                batch_number="LOT-DUP",
                quantity=1.0,
                unit=ReagentUnit.ML,
                min_threshold=0.0,
                storage_location="Cabinet",
                expiration_date=date(2027, 1, 1),
            )
        self.assertEqual(archived_reagent_context.exception.status_code, 409)

    def test_archived_visibility_is_role_aware(self) -> None:
        active_equipment_id = self.make_equipment(code="EQ-ACTIVE-VIS")
        archived_equipment_id = self.make_equipment(code="EQ-ARCHIVED-VIS")
        archive_equipment(self.session, self.actor("admin"), archived_equipment_id)

        active_reagent_id = self.make_reagent(name="Active Reagent", batch_number="LOT-ACTIVE")
        archived_reagent_id = self.make_reagent(
            name="Archived Reagent",
            batch_number="LOT-ARCHIVED",
        )
        archive_reagent(self.session, self.actor("admin"), archived_reagent_id)

        student_equipment = set(
            self.session.scalars(
                scope_equipment_query(select(Equipment), self.actor("student"))
            )
        )
        admin_equipment = set(
            self.session.scalars(
                scope_equipment_query(select(Equipment), self.actor("admin"))
            )
        )
        laboran_equipment = set(
            self.session.scalars(
                scope_equipment_query(select(Equipment), self.actor("laboran"))
            )
        )
        self.assertEqual(
            {record.id for record in student_equipment},
            {active_equipment_id},
        )
        self.assertEqual(
            {record.id for record in admin_equipment},
            {active_equipment_id, archived_equipment_id},
        )
        self.assertEqual(
            {record.id for record in laboran_equipment},
            {active_equipment_id, archived_equipment_id},
        )

        student_reagents = set(
            self.session.scalars(
                scope_reagent_query(select(Reagent), self.actor("student"))
            )
        )
        admin_reagents = set(
            self.session.scalars(
                scope_reagent_query(select(Reagent), self.actor("admin"))
            )
        )
        self.assertEqual({record.id for record in student_reagents}, {active_reagent_id})
        self.assertEqual(
            {record.id for record in admin_reagents},
            {active_reagent_id, archived_reagent_id},
        )

        with self.assertRaises(HTTPException) as student_detail_context:
            get_scoped_equipment(
                self.session,
                self.actor("student"),
                archived_equipment_id,
            )
        self.assertEqual(student_detail_context.exception.status_code, 404)
        self.assertEqual(
            get_scoped_equipment(
                self.session,
                self.actor("admin"),
                archived_equipment_id,
            ).id,
            archived_equipment_id,
        )

        with self.assertRaises(HTTPException) as student_reagent_context:
            get_scoped_reagent(
                self.session,
                self.actor("student"),
                archived_reagent_id,
            )
        self.assertEqual(student_reagent_context.exception.status_code, 404)

    def test_audit_failure_rolls_back_each_inventory_mutation(self) -> None:
        cases = (
            "equipment_create",
            "equipment_update",
            "equipment_archive",
            "reagent_create",
            "reagent_update",
            "reagent_archive",
        )
        for case in cases:
            with self.subTest(case=case):
                self._exercise_audit_rollback(case)

    def _exercise_audit_rollback(self, case: str) -> None:
        baseline_audits = self.audit_count()
        admin = self.actor("admin")

        with patch(
            "app.services.inventory.record_inventory_audit",
            side_effect=RuntimeError("forced audit failure"),
        ):
            if case == "equipment_create":
                with self.assertRaises(RuntimeError):
                    create_equipment(
                        self.session,
                        admin,
                        laboratory_id=self.lab_a_id,
                        asset_code="EQ-ROLLBACK-CREATE",
                        name="Rollback create",
                        storage_location="Bench",
                    )
                self.assertIsNone(
                    self.session.scalar(
                        select(Equipment).where(
                            Equipment.asset_code_key == "EQ-ROLLBACK-CREATE"
                        )
                    )
                )
            elif case == "equipment_update":
                equipment_id = self.make_equipment(
                    code="EQ-ROLLBACK-UPDATE",
                    name="Original",
                )
                with self.assertRaises(RuntimeError):
                    update_equipment(
                        self.session,
                        admin,
                        equipment_id,
                        name="Changed",
                    )
                self.assertEqual(self.session.get(Equipment, equipment_id).name, "Original")
            elif case == "equipment_archive":
                equipment_id = self.make_equipment(code="EQ-ROLLBACK-ARCHIVE")
                with self.assertRaises(RuntimeError):
                    archive_equipment(self.session, admin, equipment_id)
                self.assertIsNone(self.session.get(Equipment, equipment_id).archived_at)
            elif case == "reagent_create":
                with self.assertRaises(RuntimeError):
                    create_reagent(
                        self.session,
                        admin,
                        laboratory_id=self.lab_a_id,
                        name="Rollback reagent",
                        batch_number="LOT-ROLLBACK-CREATE",
                        quantity=1.0,
                        unit=ReagentUnit.ML,
                        min_threshold=0.0,
                        storage_location="Cabinet",
                        expiration_date=date(2027, 1, 1),
                    )
                self.assertIsNone(
                    self.session.scalar(
                        select(Reagent).where(
                            Reagent.batch_number_key == "lot-rollback-create"
                        )
                    )
                )
            elif case == "reagent_update":
                reagent_id = self.make_reagent(
                    name="Rollback Update",
                    batch_number="LOT-ROLLBACK-UPDATE",
                )
                with self.assertRaises(RuntimeError):
                    update_reagent(
                        self.session,
                        admin,
                        reagent_id,
                        name="Changed Reagent",
                    )
                self.assertEqual(
                    self.session.get(Reagent, reagent_id).name,
                    "Rollback Update",
                )
            elif case == "reagent_archive":
                reagent_id = self.make_reagent(
                    name="Rollback Archive",
                    batch_number="LOT-ROLLBACK-ARCHIVE",
                )
                with self.assertRaises(RuntimeError):
                    archive_reagent(self.session, admin, reagent_id)
                self.assertIsNone(self.session.get(Reagent, reagent_id).archived_at)

        self.assertEqual(self.audit_count(), baseline_audits)


class InventoryIntegrityErrorTranslationTests(unittest.TestCase):
    @staticmethod
    def _integrity_error(message: str) -> IntegrityError:
        return IntegrityError("INSERT INTO inventory", {}, Exception(message))

    def test_asset_code_key_uniqueness_is_translated(self) -> None:
        cases = (
            "UNIQUE constraint failed: equipment.asset_code_key",
            "duplicate key value violates unique constraint "
            '"uq_equipment_asset_code_key"',
        )
        for message in cases:
            with self.subTest(message=message):
                translated = _translate_integrity_error(
                    self._integrity_error(message)
                )
                self.assertIsNotNone(translated)
                self.assertEqual(translated.status_code, 409)
                self.assertEqual(translated.detail, "Asset code already exists.")

    def test_legacy_asset_code_uniqueness_is_translated(self) -> None:
        cases = (
            "UNIQUE constraint failed: equipment.asset_code",
            "duplicate key value violates unique constraint "
            '"ix_equipment_asset_code"',
        )
        for message in cases:
            with self.subTest(message=message):
                translated = _translate_integrity_error(
                    self._integrity_error(message)
                )
                self.assertIsNotNone(translated)
                self.assertEqual(translated.status_code, 409)
                self.assertEqual(translated.detail, "Asset code already exists.")

    def test_unrelated_integrity_errors_are_not_translated(self) -> None:
        cases = (
            "NOT NULL constraint failed: equipment.asset_code",
            "CHECK constraint failed: ck_equipment_asset_code_key_nonblank",
            "UNIQUE constraint failed: laboratories.code",
            "UNIQUE constraint failed: users.email",
        )
        for message in cases:
            with self.subTest(message=message):
                self.assertIsNone(
                    _translate_integrity_error(self._integrity_error(message))
                )

    def test_reagent_batch_uniqueness_is_still_translated(self) -> None:
        message = (
            "UNIQUE constraint failed: reagents.laboratory_id, "
            "reagents.name_key, reagents.batch_number_key"
        )
        translated = _translate_integrity_error(self._integrity_error(message))
        self.assertIsNotNone(translated)
        self.assertEqual(translated.status_code, 409)
        self.assertEqual(translated.detail, "Reagent batch already exists.")


if __name__ == "__main__":
    unittest.main()
