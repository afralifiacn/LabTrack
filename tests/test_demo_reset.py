"""Sprint 6: Admin-only reset of disposable demo data (TC-ADM-01, TC-ADM-02)."""

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentLog,
    InventoryAudit,
    Laboratory,
    Reagent,
    RepairProposal,
    Reservation,
    ReservationStatus,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.demo_reset import demo_reset_unavailable_reason
from app.services.incidents import assess_incident, create_incident, create_repair_proposal
from app.services.inventory import create_equipment
from seed_data import EQUIPMENT_DATA, REAGENT_DATA, USER_DATA
from tests.sprint6_support import SeededAppTestCase, past_wib


RESET_PATH = "/admin/reset-demo-data"
EXPECTED_TRIGGERS = {
    "trg_inventory_audits_prevent_update",
    "trg_inventory_audits_prevent_replace",
    "trg_inventory_audits_prevent_delete",
}


class DemoResetTestCase(SeededAppTestCase):
    demo_reset_enabled = True

    def reset_form(self, confirmation: str = "RESET") -> dict[str, str]:
        status, _, body = self.fetch("GET", RESET_PATH)
        self.assertEqual(status, 200)
        return {"csrf_token": self.csrf_from(body), "confirmation": confirmation}

    def dirty_the_database(self) -> None:
        """Create the kinds of records a demo session leaves behind."""
        self.add_reservation(
            "EQ-KFM-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=2)
        )
        self.add_reservation(
            "EQ-MIKRO-001", "researcher", ReservationStatus.APPROVED, start_offset=timedelta(days=3)
        )
        self.add_user("visitor", UserRole.STUDENT)
        with self.session() as db:
            incident = create_incident(
                db,
                self.get_user(db, "student"),
                equipment_id=self.equipment_ids["EQ-KFM-002"],
                incident_date=past_wib(),
                initial_severity="CRITICAL",
                description="Burning smell from lamp housing.",
            )
            laboran = self.get_user(db, "laboran")
            assess_incident(
                db,
                laboran,
                incident_id=incident.id,
                technical_findings="Lamp power supply failure.",
                verified_severity="CRITICAL",
                responsibility_verdict="NORMAL_WEAR_AND_TEAR",
            )
            create_repair_proposal(
                db,
                laboran,
                incident_id=incident.id,
                proposed_resolution_type="VENDOR_SERVICE",
                proposal_notes="Replace power supply.",
                proposed_estimated_cost=1500000,
                proposed_funding_source="LAB_BUDGET",
            )
            create_equipment(
                db,
                self.get_user(db, "admin"),
                laboratory_id=self.lab_ids["LAB-KFM"],
                asset_code="EQ-KFM-099",
                name="Temporary Demo Asset",
                storage_location="Demo Bench",
            )
            reagent = db.scalar(select(Reagent).where(Reagent.batch_number == "DEMO-KFM-001"))
            reagent.quantity = 0.01
            db.add(
                Laboratory(
                    code="LAB-TEMP",
                    name="Temporary Demo Laboratory",
                    room_location="Nowhere",
                )
            )
            student = self.get_user(db, "student")
            student.name = "Renamed During Demo"
            db.commit()

    def snapshot(self) -> dict[str, object]:
        with self.session() as db:
            return {
                "users": sorted(
                    (user.id, user.email, user.name, user.role, user.password_hash)
                    for user in db.scalars(select(User))
                ),
                "counts": {
                    model.__tablename__: db.scalar(select(func.count()).select_from(model))
                    for model in (
                        Laboratory,
                        UserLaboratory,
                        Equipment,
                        Reagent,
                        Reservation,
                        EquipmentIncident,
                        IncidentLog,
                        RepairProposal,
                        InventoryAudit,
                    )
                },
                "equipment": sorted(
                    (item.asset_code, item.operational_status, item.is_manually_restricted)
                    for item in db.scalars(select(Equipment))
                ),
                "triggers": self.trigger_names(db),
            }

    def trigger_names(self, db) -> set[str]:
        return set(
            db.scalars(text("SELECT name FROM sqlite_master WHERE type = 'trigger'")).all()
        )


class DemoResetAuthorizationTests(DemoResetTestCase):
    def test_non_admin_roles_are_forbidden(self) -> None:
        for key in ("laboran", "student", "researcher"):
            with self.subTest(role=key):
                self.login_as(key)
                self.assertEqual(self.fetch("GET", RESET_PATH)[0], 403)
                status, _, _ = self.fetch(
                    "POST", RESET_PATH, {"confirmation": "RESET", "csrf_token": "x" * 43}
                )
                self.assertEqual(status, 403)

    def test_anonymous_requests_require_authentication(self) -> None:
        self.assertEqual(self.fetch("GET", RESET_PATH)[0], 401)
        self.assertEqual(self.fetch("POST", RESET_PATH, {"confirmation": "RESET"})[0], 401)

    def test_non_admin_attempt_changes_nothing(self) -> None:
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("laboran")
        self.fetch("POST", RESET_PATH, {"confirmation": "RESET"})
        self.assertEqual(self.snapshot(), before)

    def test_missing_or_invalid_csrf_is_rejected(self) -> None:
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("admin")
        self.reset_form()
        for form in ({"confirmation": "RESET"}, {"confirmation": "RESET", "csrf_token": "x" * 43}):
            with self.subTest(form=form):
                self.assertEqual(self.fetch("POST", RESET_PATH, form)[0], 403)
        self.assertEqual(self.snapshot(), before)

    def test_confirmation_phrase_is_required(self) -> None:
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("admin")
        for phrase in ("", "reset", "yes", "RESET please"):
            with self.subTest(phrase=phrase):
                status, _, body = self.fetch("POST", RESET_PATH, self.reset_form(phrase))
                self.assertEqual(status, 422)
                self.assertIn(b'data-testid="reset-error"', body)
        self.assertEqual(self.snapshot(), before)


class DemoResetGateTests(DemoResetTestCase):
    def test_reset_is_refused_when_flag_is_disabled(self) -> None:
        self.settings.DEMO_RESET_ENABLED = False
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("admin")
        status, _, body = self.fetch("GET", RESET_PATH)
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="reset-unavailable"', body)
        self.assertNotIn(b'data-testid="reset-form"', body)
        status, _, _ = self.fetch(
            "POST", RESET_PATH, {"csrf_token": self.csrf_from(body), "confirmation": "RESET"}
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.snapshot(), before)

    def test_reset_is_refused_outside_demo_environments(self) -> None:
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("admin")
        form = self.reset_form()
        for environment in ("production", "staging", "test"):
            with self.subTest(environment=environment):
                self.settings.ENVIRONMENT = environment
                self.assertEqual(self.fetch("POST", RESET_PATH, form)[0], 409)
        self.assertEqual(self.snapshot(), before)

    def test_protected_and_non_sqlite_databases_are_refused(self) -> None:
        settings = Settings(
            _env_file=None,
            SECRET_KEY="unused",
            ENVIRONMENT=" Demo ",
            DEMO_RESET_ENABLED=True,
        )
        protected = create_engine("sqlite:///./labtrack.db")
        protected_upper = create_engine("sqlite:////tmp/somewhere/LabTrack.DB")
        disposable = create_engine("sqlite:///./labtrack-demo.db")
        try:
            self.assertIn("labtrack.db", demo_reset_unavailable_reason(settings, protected))
            self.assertIn("labtrack.db", demo_reset_unavailable_reason(settings, protected_upper))
            self.assertIsNone(demo_reset_unavailable_reason(settings, disposable))
        finally:
            for engine in (protected, protected_upper, disposable):
                engine.dispose()

    def test_missing_demo_account_aborts_without_changes(self) -> None:
        self.dirty_the_database()
        with self.session() as db:
            self.get_user(db, "researcher").role = UserRole.STUDENT.value
            db.commit()
        before = self.snapshot()
        self.login_as("admin")
        status, _, body = self.fetch("POST", RESET_PATH, self.reset_form())
        self.assertEqual(status, 409)
        self.assertIn(b"four seeded demo accounts", body)
        self.assertEqual(self.snapshot(), before)


class DemoResetBehaviourTests(DemoResetTestCase):
    def test_admin_reset_restores_seed_state(self) -> None:
        with self.session() as db:
            original_users = {
                user.email: (user.id, user.password_hash) for user in db.scalars(select(User))
            }
        self.dirty_the_database()
        self.login_as("admin")
        status, headers, _ = self.fetch("POST", RESET_PATH, self.reset_form())
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/dashboard")

        state = self.snapshot()
        self.assertEqual(
            state["counts"],
            {
                "laboratories": 6,
                "user_laboratories": 6,
                "equipment": len(EQUIPMENT_DATA),
                "reagents": len(REAGENT_DATA),
                "reservations": 0,
                "equipment_incidents": 0,
                "incident_logs": 0,
                "repair_proposals": 0,
                "inventory_audits": 0,
            },
        )
        self.assertEqual(
            state["equipment"],
            sorted((row[1], row[6].value, row[7]) for row in EQUIPMENT_DATA),
        )
        self.assertEqual(state["triggers"], EXPECTED_TRIGGERS)
        expected_users = {values["email"]: values for values in USER_DATA}
        self.assertEqual({row[1] for row in state["users"]}, set(expected_users))
        for user_id, email, name, role, password_hash in state["users"]:
            self.assertEqual((user_id, password_hash), original_users[email])
            self.assertEqual(name, expected_users[email]["name"])
            self.assertEqual(role, expected_users[email]["role"].value)
        with self.session() as db:
            reagent = db.scalar(select(Reagent).where(Reagent.batch_number == "DEMO-KFM-001"))
            self.assertEqual(reagent.quantity, 2.0)

        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="dashboard-admin"', body)
        self.assertIn(b"Demo data was reset", body)

    def test_audit_immutability_is_enforced_again_after_reset(self) -> None:
        self.dirty_the_database()
        self.login_as("admin")
        self.assertEqual(self.fetch("POST", RESET_PATH, self.reset_form())[0], 303)
        with self.session() as db:
            create_equipment(
                db,
                self.get_user(db, "admin"),
                laboratory_id=self.lab_ids_after_reset(db)["LAB-KFM"],
                asset_code="EQ-KFM-100",
                name="Post-reset Asset",
                storage_location="Bench",
            )
            self.assertEqual(db.scalar(select(func.count()).select_from(InventoryAudit)), 1)
            with self.assertRaises(IntegrityError):
                db.execute(text("DELETE FROM inventory_audits"))
                db.flush()
            db.rollback()

    def lab_ids_after_reset(self, db) -> dict[str, int]:
        return {lab.code: lab.id for lab in db.scalars(select(Laboratory))}

    def test_failure_mid_reset_rolls_everything_back(self) -> None:
        self.dirty_the_database()
        before = self.snapshot()
        self.login_as("admin")
        form = self.reset_form()
        with patch(
            "seed_data._seed_assignments_and_inventory",
            side_effect=RuntimeError("injected reset failure"),
        ):
            with self.assertRaises(RuntimeError):
                self.fetch("POST", RESET_PATH, form)
        self.assertEqual(self.snapshot(), before)

    def test_reset_is_repeatable(self) -> None:
        self.login_as("admin")
        for _ in range(2):
            self.assertEqual(self.fetch("POST", RESET_PATH, self.reset_form())[0], 303)
        self.assertEqual(self.snapshot()["counts"]["equipment"], len(EQUIPMENT_DATA))

    def test_reservation_and_incident_flows_work_after_reset(self) -> None:
        self.dirty_the_database()
        self.login_as("admin")
        self.assertEqual(self.fetch("POST", RESET_PATH, self.reset_form())[0], 303)
        with self.session() as db:
            equipment = db.scalar(select(Equipment).where(Equipment.asset_code == "EQ-KFM-002"))
            incident = create_incident(
                db,
                self.get_user(db, "student"),
                equipment_id=equipment.id,
                incident_date=past_wib(),
                initial_severity="MINOR",
                description="Post-reset report.",
            )
            self.assertIsNone(incident.responsible_party_id)


if __name__ == "__main__":
    unittest.main()
