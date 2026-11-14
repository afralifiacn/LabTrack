"""Sprint 6: end-to-end walk through the full LabTrack lifecycle over HTTP.

Covers TC-RES-01/02/03, TC-RES-07A/B, TC-INC-02, TC-INC-04, TC-FIN-02 and
TC-FIN-04 against the seeded demo dataset, and checks that each role's
dashboard reflects the resulting state.
"""

from datetime import datetime, timedelta, timezone
import unittest

from sqlalchemy import select

from app.core.timezone import format_wib_input
from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentStatus,
    OperationalStatus,
    ProposalApprovalStatus,
    RepairProposal,
    Reservation,
    ReservationStatus,
)
from tests.sprint6_support import SeededAppTestCase, past_wib


ASSET = "EQ-KFM-001"


def _slot(day_offset: int, start_hour: int, end_hour: int) -> tuple[str, str]:
    base = (datetime.now(timezone.utc) + timedelta(days=day_offset)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return (
        format_wib_input(base + timedelta(hours=start_hour)),
        format_wib_input(base + timedelta(hours=end_hour)),
    )


class EndToEndLifecycleTests(SeededAppTestCase):
    def act_as(self, key: str) -> str:
        self.login_as(key)
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(status, 200)
        return self.csrf_from(body)

    def post(self, path: str, token: str, **fields) -> tuple[int, dict, bytes]:
        return self.fetch("POST", path, {"csrf_token": token, **fields})

    def reserve(self, key: str, start: str, end: str) -> tuple[int, dict, bytes]:
        token = self.act_as(key)
        return self.post(
            "/reservations",
            token,
            equipment_id=str(self.equipment_ids[ASSET]),
            start_time=start,
            end_time=end,
            purpose=f"{key} HPLC assay",
        )

    def reservation_status(self, reservation_id: int) -> str:
        with self.session() as db:
            return db.get(Reservation, reservation_id).status

    def equipment(self) -> Equipment:
        with self.session() as db:
            item = db.get(Equipment, self.equipment_ids[ASSET])
            db.expunge(item)
            return item

    def latest_id(self, model) -> int:
        with self.session() as db:
            return db.scalar(select(model.id).order_by(model.id.desc()).limit(1))

    def test_full_reservation_incident_and_repair_lifecycle(self) -> None:
        # TC-RES-01: overlapping requests coexist as PENDING.
        self.assertEqual(self.reserve("student", *_slot(3, 2, 4))[0], 303)
        student_res = self.latest_id(Reservation)
        self.assertEqual(self.reserve("researcher", *_slot(3, 3, 5))[0], 303)
        researcher_res = self.latest_id(Reservation)
        # TC-RES-02: an exactly adjacent slot is not an overlap.
        self.assertEqual(self.reserve("researcher", *_slot(3, 4, 6))[0], 303)
        adjacent_res = self.latest_id(Reservation)
        for reservation_id in (student_res, researcher_res, adjacent_res):
            self.assertEqual(self.reservation_status(reservation_id), "PENDING")

        token = self.act_as("laboran")
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(body.count(b'data-testid="pending-reservation-item"'), 3)

        # TC-RES-03: approval auto-rejects the overlapping pending request.
        self.assertEqual(self.post(f"/reservations/{student_res}/approve", token)[0], 303)
        self.assertEqual(self.reservation_status(student_res), "APPROVED")
        self.assertEqual(self.reservation_status(researcher_res), "REJECTED")
        with self.session() as db:
            self.assertTrue(db.get(Reservation, researcher_res).rejection_reason)
        self.assertEqual(self.post(f"/reservations/{adjacent_res}/approve", token)[0], 303)
        self.assertEqual(self.reservation_status(adjacent_res), "APPROVED")

        self.act_as("student")
        status, _, body = self.fetch("GET", "/dashboard")
        self.assertIn(f'href="/reservations/{student_res}"'.encode(), body)
        self.assertEqual(body.count(b'data-testid="upcoming-reservation-item"'), 1)

        # TC-INC-02 / TC-INC-04: a critical report takes the asset out of
        # service immediately and never assigns blame to the reporter.
        token = self.act_as("student")
        status, _, _ = self.post(
            "/incidents",
            token,
            equipment_id=str(self.equipment_ids[ASSET]),
            incident_date=past_wib(),
            initial_severity="CRITICAL",
            description="Pump makes grinding noise and smells hot.",
        )
        self.assertEqual(status, 303)
        incident_id = self.latest_id(EquipmentIncident)
        self.assertEqual(self.equipment().operational_status, OperationalStatus.OUT_OF_SERVICE.value)
        with self.session() as db:
            self.assertIsNone(db.get(EquipmentIncident, incident_id).responsible_party_id)

        # TC-RES-07A: out-of-service equipment cannot be booked.
        before = self.latest_id(Reservation)
        self.assertEqual(self.reserve("researcher", *_slot(5, 2, 4))[0], 409)
        self.assertEqual(self.latest_id(Reservation), before)

        token = self.act_as("admin")
        _, _, body = self.fetch("GET", "/dashboard")
        self.assertIn(f'href="/incidents/{incident_id}"'.encode(), body)
        self.assertIn(b'data-testid="critical-incident-item"', body)

        token = self.act_as("laboran")
        status, _, _ = self.post(
            f"/incidents/{incident_id}/assess",
            token,
            technical_findings="Worn pump piston seal.",
            verified_severity="CRITICAL",
            responsibility_verdict="NORMAL_WEAR_AND_TEAR",
            responsibility_notes="",
        )
        self.assertEqual(status, 303)
        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals",
            token,
            proposed_resolution_type="VENDOR_SERVICE",
            proposal_notes="Vendor to replace the piston seal kit.",
            proposed_estimated_cost="3500000",
            proposed_funding_source="LAB_BUDGET",
        )
        self.assertEqual(status, 303)
        proposal_id = self.latest_id(RepairProposal)

        token = self.act_as("admin")
        _, _, body = self.fetch("GET", "/dashboard")
        self.assertEqual(body.count(b'data-testid="pending-proposal-item"'), 1)

        # TC-FIN-02: the Admin's funding decision is stored separately.
        status, _, _ = self.post(
            f"/incidents/{incident_id}/proposals/{proposal_id}/approve",
            token,
            final_approved_cost="3000000",
            final_funding_source="FACULTY_BUDGET",
            admin_notes="Faculty covers instrument maintenance.",
        )
        self.assertEqual(status, 303)
        with self.session() as db:
            proposal = db.get(RepairProposal, proposal_id)
            self.assertEqual(proposal.approval_status, ProposalApprovalStatus.APPROVED.value)
            self.assertEqual(proposal.proposed_funding_source, "LAB_BUDGET")
            self.assertEqual(proposal.final_funding_source, "FACULTY_BUDGET")
            self.assertEqual(db.get(EquipmentIncident, incident_id).status, IncidentStatus.REPAIR_IN_PROGRESS.value)
        self.assertEqual(self.equipment().operational_status, OperationalStatus.UNDER_MAINTENANCE.value)

        # TC-RES-07B: under-maintenance equipment cannot be booked either.
        self.assertEqual(self.reserve("researcher", *_slot(6, 2, 4))[0], 409)
        self.assertEqual(self.latest_id(Reservation), before)

        # TC-FIN-04: completing the repair restores availability and closes the incident.
        token = self.act_as("laboran")
        status, _, _ = self.post(
            f"/incidents/{incident_id}/complete",
            token,
            final_condition="GOOD",
            resolution_type="",
            resolution_notes="Seal kit replaced and pressure test passed.",
        )
        self.assertEqual(status, 303)
        equipment = self.equipment()
        self.assertEqual(equipment.operational_status, OperationalStatus.AVAILABLE.value)
        self.assertEqual(equipment.condition, "GOOD")
        with self.session() as db:
            self.assertEqual(db.get(EquipmentIncident, incident_id).status, IncidentStatus.CLOSED.value)

        self.assertEqual(self.reserve("researcher", *_slot(7, 2, 4))[0], 303)

        self.act_as("student")
        _, _, body = self.fetch("GET", "/dashboard")
        self.assertIn(b'data-testid="my-incident-item"', body)
        self.assertIn(b">Closed<", body)
        self.assertNotIn(b"Worn pump piston seal", body)

        self.act_as("admin")
        _, _, body = self.fetch("GET", "/dashboard")
        self.assertNotIn(b'data-testid="critical-incident-item"', body)
        self.assertNotIn(b'data-testid="pending-proposal-item"', body)


if __name__ == "__main__":
    unittest.main()
