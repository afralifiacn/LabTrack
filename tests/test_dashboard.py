"""Sprint 6: role-tailored dashboards."""

from datetime import date, datetime, timedelta, timezone
import unittest

from sqlalchemy import select

from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentStatus,
    OperationalStatus,
    ReservationStatus,
    UserRole,
)
from app.services.dashboard import (
    AdminDashboard,
    LaboranDashboard,
    MemberDashboard,
    build_dashboard,
)
from app.services.incidents import (
    assess_incident,
    create_incident,
    create_repair_proposal,
)
from seed_data import EQUIPMENT_DATA, REAGENT_DATA, SEED_REFERENCE_DATE
from tests.sprint6_support import SeededAppTestCase, past_wib


def _expected_reagent_counts(lab_codes: set[str] | None, today: date) -> dict[str, int]:
    counts = {"total": 0, "low": 0, "expiring": 0, "expired": 0, "alerting": 0}
    for lab, _name, _batch, qty, _unit, threshold, _loc, offset in REAGENT_DATA:
        if lab_codes is not None and lab not in lab_codes:
            continue
        days = (SEED_REFERENCE_DATE + timedelta(days=offset) - today).days
        low = qty <= threshold
        counts["total"] += 1
        counts["low"] += low
        counts["expiring"] += 0 <= days <= 30
        counts["expired"] += days < 0
        counts["alerting"] += low or days <= 30
    return counts


def _expected_equipment(lab_codes: set[str] | None) -> list[tuple]:
    return [row for row in EQUIPMENT_DATA if lab_codes is None or row[0] in lab_codes]


class DashboardServiceTests(SeededAppTestCase):
    today = SEED_REFERENCE_DATE

    def report(self, db, reporter_key: str, asset_code: str, severity: str, text: str):
        return create_incident(
            db,
            self.get_user(db, reporter_key),
            equipment_id=self.equipment_ids[asset_code],
            incident_date=past_wib(),
            initial_severity=severity,
            description=text,
        )

    def test_admin_dashboard_summarises_all_six_laboratories(self) -> None:
        with self.session() as db:
            dashboard = build_dashboard(db, self.get_user(db, "admin"), today=self.today)

        self.assertIsInstance(dashboard, AdminDashboard)
        self.assertEqual(len(dashboard.laboratories), 6)
        rows = _expected_equipment(None)
        self.assertEqual(dashboard.equipment.total, len(rows))
        self.assertEqual(
            dashboard.equipment.available,
            sum(row[6] is OperationalStatus.AVAILABLE for row in rows),
        )
        self.assertEqual(
            dashboard.equipment.unavailable,
            sum(
                row[6] in (OperationalStatus.OUT_OF_SERVICE, OperationalStatus.UNDER_MAINTENANCE)
                for row in rows
            ),
        )
        self.assertEqual(dashboard.equipment.restricted, sum(row[7] for row in rows))

        expected = _expected_reagent_counts(None, self.today)
        self.assertEqual(dashboard.reagents.total, expected["total"])
        self.assertEqual(dashboard.reagents.low_stock, expected["low"])
        self.assertEqual(dashboard.reagents.expiring, expected["expiring"])
        self.assertEqual(dashboard.reagents.expired, expected["expired"])
        self.assertEqual(dashboard.pending_proposal_count, 0)
        self.assertEqual(dashboard.critical_incident_count, 0)

    def test_archived_inventory_is_excluded_from_metrics(self) -> None:
        with self.session() as db:
            equipment = db.get(Equipment, self.equipment_ids["EQ-KFM-001"])
            equipment.archived_at = datetime.now(timezone.utc)
            equipment.archived_by_id = self.user_ids["admin"]
            db.commit()
            dashboard = build_dashboard(db, self.get_user(db, "admin"), today=self.today)
        self.assertEqual(dashboard.equipment.total, len(EQUIPMENT_DATA) - 1)
        kfm = next(lab for lab in dashboard.laboratories if lab.code == "LAB-KFM")
        self.assertEqual(kfm.equipment.total, 2)

    def test_admin_sees_pending_proposals_and_open_critical_incidents(self) -> None:
        with self.session() as db:
            critical = self.report(db, "student", "EQ-KFM-001", "CRITICAL", "Smoke from pump")
            escalated = self.report(db, "researcher", "EQ-MIKRO-001", "MINOR", "Fan noise")
            minor = self.report(db, "student", "EQ-FITOKIMIA-001", "MINOR", "Loose knob")
            laboran = self.get_user(db, "laboran")
            assess_incident(
                db,
                laboran,
                incident_id=escalated.id,
                technical_findings="Blower motor seized.",
                verified_severity="CRITICAL",
                responsibility_verdict="NORMAL_WEAR_AND_TEAR",
            )
            assess_incident(
                db,
                laboran,
                incident_id=critical.id,
                technical_findings="Pump seal failure.",
                verified_severity="CRITICAL",
                responsibility_verdict="MANUFACTURER_DEFECT",
            )
            create_repair_proposal(
                db,
                laboran,
                incident_id=critical.id,
                proposed_resolution_type="VENDOR_SERVICE",
                proposal_notes="Vendor seal replacement.",
                proposed_estimated_cost=2500000,
                proposed_funding_source="EQUIPMENT_WARRANTY",
            )
            dashboard = build_dashboard(db, self.get_user(db, "admin"), today=self.today)

            self.assertEqual(dashboard.pending_proposal_count, 1)
            self.assertEqual(dashboard.pending_proposals[0].incident_id, critical.id)
            critical_ids = {item.id for item in dashboard.critical_incidents}
            self.assertEqual(critical_ids, {critical.id, escalated.id})
            self.assertNotIn(minor.id, critical_ids)
            self.assertEqual(dashboard.open_incidents, 3)

            closed = db.get(EquipmentIncident, escalated.id)
            closed.status = IncidentStatus.CLOSED.value
            db.commit()
            dashboard = build_dashboard(db, self.get_user(db, "admin"), today=self.today)
            self.assertEqual({item.id for item in dashboard.critical_incidents}, {critical.id})
            self.assertEqual(dashboard.open_incidents, 2)

    def test_laboran_dashboard_is_limited_to_assigned_laboratories(self) -> None:
        self.add_user("kfm_laboran", UserRole.LAB_ASSISTANT, ("LAB-KFM",))
        kfm_pending = self.add_reservation(
            "EQ-KFM-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=2)
        )
        self.add_reservation(
            "EQ-MIKRO-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=2)
        )
        self.add_reservation(
            "EQ-KFM-002", "researcher", ReservationStatus.APPROVED, start_offset=timedelta(days=3)
        )
        with self.session() as db:
            kfm_incident = self.report(db, "student", "EQ-KFM-002", "MINOR", "Lamp flicker")
            self.report(db, "student", "EQ-MIKRO-003", "MINOR", "Door seal")
            dashboard = build_dashboard(
                db, self.get_user(db, "kfm_laboran"), today=self.today
            )

        self.assertIsInstance(dashboard, LaboranDashboard)
        self.assertEqual([lab.code for lab in dashboard.laboratories], ["LAB-KFM"])
        self.assertEqual([item.id for item in dashboard.pending_reservations], [kfm_pending])
        self.assertEqual(dashboard.pending_reservation_count, 1)
        self.assertEqual([item.id for item in dashboard.attention_incidents], [kfm_incident.id])
        self.assertTrue(
            all(item.laboratory_id == self.lab_ids["LAB-KFM"] for item in dashboard.equipment_alerts)
        )
        # EQ-KFM-003 is seeded out of service; EQ-KFM-002 now needs inspection.
        self.assertEqual(
            {item.asset_code for item in dashboard.equipment_alerts},
            {"EQ-KFM-002", "EQ-KFM-003"},
        )
        expected = _expected_reagent_counts({"LAB-KFM"}, self.today)
        self.assertEqual(dashboard.reagent_alert_count, expected["alerting"])
        self.assertTrue(
            all(alert.reagent.laboratory_id == self.lab_ids["LAB-KFM"] for alert in dashboard.reagent_alerts)
        )

    def test_unassigned_laboran_sees_an_empty_dashboard(self) -> None:
        self.add_user("idle_laboran", UserRole.LAB_ASSISTANT)
        self.add_reservation(
            "EQ-KFM-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=2)
        )
        with self.session() as db:
            dashboard = build_dashboard(db, self.get_user(db, "idle_laboran"), today=self.today)
        self.assertEqual(dashboard.laboratories, ())
        self.assertEqual(dashboard.pending_reservation_count, 0)
        self.assertEqual(dashboard.equipment_alert_count, 0)
        self.assertEqual(dashboard.reagent_alert_count, 0)

    def test_member_dashboard_shows_only_own_bookings(self) -> None:
        upcoming = self.add_reservation(
            "EQ-KFM-001", "student", ReservationStatus.APPROVED, start_offset=timedelta(days=1)
        )
        in_progress = self.add_reservation(
            "EQ-KFM-002", "student", ReservationStatus.APPROVED, start_offset=timedelta(hours=-1)
        )
        self.add_reservation(
            "EQ-MIKRO-001", "student", ReservationStatus.APPROVED, start_offset=timedelta(days=-2)
        )
        pending = self.add_reservation(
            "EQ-MIKRO-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=4)
        )
        self.add_reservation(
            "EQ-FITOKIMIA-001", "student", ReservationStatus.REJECTED, start_offset=timedelta(days=4)
        )
        self.add_reservation(
            "EQ-KFM-001", "researcher", ReservationStatus.APPROVED, start_offset=timedelta(days=5)
        )
        self.add_reservation(
            "EQ-KFM-001", "researcher", ReservationStatus.PENDING, start_offset=timedelta(days=6)
        )
        with self.session() as db:
            dashboard = build_dashboard(db, self.get_user(db, "student"), today=self.today)

        self.assertIsInstance(dashboard, MemberDashboard)
        self.assertEqual(
            [item.id for item in dashboard.upcoming_reservations],
            [in_progress, upcoming],
        )
        self.assertEqual([item.id for item in dashboard.pending_reservations], [pending])

    def test_member_incident_updates_never_expose_internal_assessment(self) -> None:
        with self.session() as db:
            own = self.report(db, "student", "EQ-KFM-001", "MINOR", "Baseline drift")
            self.report(db, "researcher", "EQ-KFM-002", "MINOR", "Researcher report")
            assess_incident(
                db,
                self.get_user(db, "laboran"),
                incident_id=own.id,
                technical_findings="SECRET-FINDING detector misaligned",
                verified_severity="MODERATE",
                responsibility_verdict="USER_NEGLIGENCE",
                responsibility_notes="SECRET-NOTE operator skipped warm-up",
            )
            dashboard = build_dashboard(db, self.get_user(db, "student"), today=self.today)

        self.assertEqual([item.id for item in dashboard.incidents], [own.id])
        self.assertEqual(dashboard.open_incident_count, 1)
        item = dashboard.incidents[0]
        self.assertEqual(item.status, IncidentStatus.UNDER_ASSESSMENT.value)
        self.assertNotIn("SECRET", item.last_update_summary or "")
        self.assertFalse(hasattr(item, "technical_findings"))


class DashboardRouteTests(SeededAppTestCase):
    def test_anonymous_home_is_the_public_landing_page(self) -> None:
        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="landing-login-link"', body)
        self.assertNotIn(b'data-testid="dashboard-', body)
        self.assertNotIn(b'data-testid="nav-landing-link"', body)

    def test_anonymous_login_page_links_back_to_home(self) -> None:
        status, _, body = self.fetch("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn(b'<a href="/" data-testid="nav-landing-link"', body)

    def test_signed_in_home_is_the_landing_page(self) -> None:
        self.login_as("student")
        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="nav-landing-link"', body)
        self.assertIn(b'<a href="/" class="flex items-center', body)
        self.assertIn(b'<a href="/dashboard" data-testid="nav-dashboard-link"', body)
        self.assertIn(b'<a href="/dashboard" data-testid="landing-dashboard-link"', body)
        self.assertNotIn(b'data-testid="landing-login-link"', body)
        self.assertNotIn(b'data-testid="dashboard-', body)

    def test_legacy_home_path_redirects_to_root(self) -> None:
        status, headers, _ = self.fetch("GET", "/home")
        self.assertEqual(status, 307)
        self.assertEqual(headers[b"location"], b"/")

    def test_anonymous_dashboard_redirects_to_login(self) -> None:
        status, headers, _ = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/login?next=/dashboard")

    def test_each_role_gets_its_dashboard(self) -> None:
        cases = {
            "admin": b'data-testid="dashboard-admin"',
            "laboran": b'data-testid="dashboard-laboran"',
            "student": b'data-testid="dashboard-member"',
            "researcher": b'data-testid="dashboard-member"',
        }
        for key, marker in cases.items():
            with self.subTest(role=key):
                self.login_as(key)
                status, _, body = self.fetch("GET", "/dashboard")
                self.assertEqual(status, 200)
                self.assertIn(marker, body)
                self.assertIn(b'data-testid="nav-dashboard-link"', body)
                if key == "admin":
                    self.assertIn(b'data-testid="dashboard-reset-link"', body)
                    self.assertEqual(body.count(b'data-testid="lab-summary-row"'), 6)
                else:
                    self.assertNotIn(b'data-testid="dashboard-reset-link"', body)

    def test_laboran_dashboard_lists_review_queue_and_alerts(self) -> None:
        self.add_reservation(
            "EQ-KFM-001", "student", ReservationStatus.PENDING, start_offset=timedelta(days=2)
        )
        self.login_as("laboran")
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="pending-reservation-item"'), 1)
        self.assertIn(b'href="/reservations?status=PENDING"', body)
        self.assertIn(b'data-testid="equipment-alert-item"', body)
        self.assertIn(b'data-testid="reagent-alert-item"', body)

    def test_member_dashboard_hides_other_users_records(self) -> None:
        self.add_reservation(
            "EQ-KFM-001", "researcher", ReservationStatus.APPROVED, start_offset=timedelta(days=1)
        )
        own = self.add_reservation(
            "EQ-MIKRO-001", "student", ReservationStatus.APPROVED, start_offset=timedelta(days=1)
        )
        self.login_as("student")
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="upcoming-reservation-item"'), 1)
        self.assertIn(f'href="/reservations/{own}"'.encode(), body)
        self.assertNotIn(b"High-Performance Liquid Chromatograph", body)

    def test_dashboard_resolves_role_from_database(self) -> None:
        self.login_as("student")
        with self.session() as db:
            self.get_user(db, "student").role = UserRole.ADMIN.value
            db.commit()
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="dashboard-admin"', body)


if __name__ == "__main__":
    unittest.main()
