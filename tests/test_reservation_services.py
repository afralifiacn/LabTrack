import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.database import Base, create_database_engine
from app.models import (
    Equipment,
    EquipmentCondition,
    Laboratory,
    OperationalStatus,
    Reservation,
    ReservationStatus,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.reservations import (
    LOCK_BUSY_MESSAGE,
    MAX_PURPOSE_LENGTH,
    MAX_REJECTION_REASON_LENGTH,
    approve_reservation,
    cancel_reservation,
    create_reservation,
    reject_reservation,
)


NOW = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)
START = "2026-11-13T09:00"
END = "2026-11-13T10:00"
START_UTC = datetime(2026, 11, 13, 2, 0, tzinfo=timezone.utc)
END_UTC = datetime(2026, 11, 13, 3, 0, tzinfo=timezone.utc)


class ReservationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_database_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self._seed()

    def tearDown(self) -> None:
        self.session.close()
        self.engine.dispose()

    def _seed(self) -> None:
        laboratories = [
            Laboratory(
                name=f"Laboratory {index}",
                code=f"LAB-{index}",
                room_location=f"Room {index}",
            )
            for index in range(1, 7)
        ]
        self.session.add_all(laboratories)
        self.session.flush()
        self.laboratory_ids = [laboratory.id for laboratory in laboratories]

        roles = {
            "admin": UserRole.ADMIN,
            "laboran": UserRole.LAB_ASSISTANT,
            "laboran_b": UserRole.LAB_ASSISTANT,
            "unassigned_laboran": UserRole.LAB_ASSISTANT,
            "student": UserRole.STUDENT,
            "researcher": UserRole.RESEARCHER,
            "invalid_role": "ROOT",
        }
        users = {
            key: User(
                name=key,
                email=f"{key}@reservation-service.test",
                password_hash="not-used-by-reservation-tests",
                role=role,
            )
            for key, role in roles.items()
        }
        self.session.add_all(users.values())
        self.session.flush()
        self.session.add_all(
            [
                UserLaboratory(
                    user_id=users["laboran"].id,
                    laboratory_id=laboratories[0].id,
                ),
                UserLaboratory(
                    user_id=users["laboran_b"].id,
                    laboratory_id=laboratories[1].id,
                ),
            ]
        )
        self.user_ids = {key: user.id for key, user in users.items()}

        equipment = {}
        for index, laboratory in enumerate(laboratories, start=1):
            key = f"eq_lab_{index}"
            equipment[key] = Equipment(
                laboratory_id=laboratory.id,
                asset_code=f"EQ-LAB-{index}",
                name=f"Lab {index} Analyzer",
                storage_location=f"Bench {index}",
                condition=EquipmentCondition.GOOD.value,
                operational_status=OperationalStatus.AVAILABLE.value,
            )
        equipment["eq_restricted"] = Equipment(
            laboratory_id=laboratories[0].id,
            asset_code="EQ-RESTRICTED",
            name="Restricted Analyzer",
            storage_location="Bench 1",
            condition=EquipmentCondition.GOOD.value,
            operational_status=OperationalStatus.AVAILABLE.value,
            is_manually_restricted=True,
        )
        equipment["eq_maintenance"] = Equipment(
            laboratory_id=laboratories[0].id,
            asset_code="EQ-MAINTENANCE",
            name="Maintenance Analyzer",
            storage_location="Bench 1",
            condition=EquipmentCondition.GOOD.value,
            operational_status=OperationalStatus.UNDER_MAINTENANCE.value,
        )
        equipment["eq_out_of_service"] = Equipment(
            laboratory_id=laboratories[0].id,
            asset_code="EQ-OUT",
            name="Out of Service Analyzer",
            storage_location="Bench 1",
            condition=EquipmentCondition.DAMAGED.value,
            operational_status=OperationalStatus.OUT_OF_SERVICE.value,
        )
        equipment["eq_archived"] = Equipment(
            laboratory_id=laboratories[0].id,
            asset_code="EQ-ARCHIVED",
            name="Archived Analyzer",
            storage_location="Bench 1",
            condition=EquipmentCondition.GOOD.value,
            operational_status=OperationalStatus.AVAILABLE.value,
            archived_at=datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
            archived_by_id=users["admin"].id,
        )
        self.session.add_all(equipment.values())
        self.session.commit()
        self.equipment_ids = {key: item.id for key, item in equipment.items()}

    def actor(self, key: str) -> User:
        return self.session.get(User, self.user_ids[key])

    def add_reservation(
        self,
        *,
        equipment_key: str = "eq_lab_1",
        user_key: str = "student",
        start: datetime = START_UTC,
        end: datetime = END_UTC,
        status: ReservationStatus = ReservationStatus.PENDING,
        purpose: str = "Service test reservation",
    ) -> int:
        reservation = Reservation(
            equipment_id=self.equipment_ids[equipment_key],
            user_id=self.user_ids[user_key],
            start_time=start,
            end_time=end,
            purpose=purpose,
            status=status.value,
        )
        self.session.add(reservation)
        self.session.commit()
        return reservation.id

    def refresh(self, reservation_id: int) -> Reservation:
        self.session.expire_all()
        reservation = self.session.get(Reservation, reservation_id)
        self.assertIsNotNone(reservation)
        return reservation

    def create(
        self,
        *,
        actor_key: str = "student",
        equipment_key: str = "eq_lab_1",
        start: str = START,
        end: str = END,
        purpose: str = "Analyze samples",
    ) -> Reservation:
        return create_reservation(
            self.session,
            self.actor(actor_key),
            equipment_id=self.equipment_ids[equipment_key],
            start_time=start,
            end_time=end,
            purpose=purpose,
            now=NOW,
        )

    def test_create_reservation_converts_wib_and_persists_utc(self) -> None:
        reservation = self.create(purpose="  Analyze samples  ")
        stored = self.refresh(reservation.id)
        self.assertEqual(stored.start_time, START_UTC)
        self.assertEqual(stored.end_time, END_UTC)
        self.assertEqual(stored.start_time.tzinfo, timezone.utc)
        self.assertEqual(stored.end_time.tzinfo, timezone.utc)
        self.assertEqual(stored.purpose, "Analyze samples")
        self.assertEqual(stored.status, ReservationStatus.PENDING.value)
        self.assertEqual(stored.user_id, self.user_ids["student"])
        self.assertIsNone(stored.reviewed_by_id)
        self.assertIsNone(stored.reviewed_at)
        self.assertIsNone(stored.rejection_reason)

    def test_student_and_researcher_can_reserve_all_six_laboratories(self) -> None:
        for index, laboratory_id in enumerate(self.laboratory_ids, start=1):
            for user_key in ("student", "researcher"):
                with self.subTest(laboratory=index, user=user_key):
                    reservation = self.create(
                        actor_key=user_key,
                        equipment_key=f"eq_lab_{index}",
                    )
                    self.assertEqual(
                        reservation.equipment.laboratory_id,
                        laboratory_id,
                    )

    def test_minimum_duration_is_thirty_minutes_inclusive(self) -> None:
        accepted = self.create(start="2026-11-13T09:00", end="2026-11-13T09:30")
        self.assertEqual(accepted.end_time - accepted.start_time, timedelta(minutes=30))

        with self.assertRaises(HTTPException) as context:
            self.create(start="2026-11-13T09:00", end="2026-11-13T09:29")
        self.assertEqual(context.exception.status_code, 422)

    def test_window_and_datetime_validation(self) -> None:
        invalid_cases = [
            {"start": "2026-11-13T10:00", "end": "2026-11-13T10:00"},
            {"start": "2026-11-13T10:00", "end": "2026-11-13T09:00"},
            {"start": "2026-11-12T00:00", "end": "2026-11-12T01:00"},
            {"start": "2026-11-13", "end": "2026-11-13T10:00"},
            {"start": "not-a-datetime", "end": END},
            {"start": START, "end": ""},
        ]
        for case in invalid_cases:
            with self.subTest(case=case):
                with self.assertRaises(HTTPException) as context:
                    self.create(**case)
                self.assertEqual(context.exception.status_code, 422)

    def test_purpose_validation_and_boundaries(self) -> None:
        accepted = self.create(purpose="p" * MAX_PURPOSE_LENGTH)
        self.assertEqual(len(accepted.purpose), MAX_PURPOSE_LENGTH)

        for purpose in ("", "   ", None, "p" * (MAX_PURPOSE_LENGTH + 1)):
            with self.subTest(length=len(purpose) if isinstance(purpose, str) else purpose):
                with self.assertRaises(HTTPException) as context:
                    self.create(purpose=purpose)
                self.assertEqual(context.exception.status_code, 422)

    def test_equipment_eligibility_and_scope_are_enforced(self) -> None:
        for equipment_key in (
            "eq_restricted",
            "eq_maintenance",
            "eq_out_of_service",
        ):
            with self.subTest(equipment=equipment_key):
                with self.assertRaises(HTTPException) as context:
                    self.create(equipment_key=equipment_key)
                self.assertEqual(context.exception.status_code, 409)

        with self.assertRaises(HTTPException) as context:
            self.create(actor_key="laboran", equipment_key="eq_archived")
        self.assertEqual(context.exception.status_code, 409)

        with self.assertRaises(HTTPException) as context:
            self.create(actor_key="laboran", equipment_key="eq_lab_2")
        self.assertEqual(context.exception.status_code, 404)

        with self.assertRaises(HTTPException) as context:
            self.create(actor_key="unassigned_laboran", equipment_key="eq_lab_1")
        self.assertEqual(context.exception.status_code, 404)

        admin_reservation = self.create(actor_key="admin", equipment_key="eq_lab_2")
        self.assertEqual(admin_reservation.user_id, self.user_ids["admin"])

        for equipment_id in (0, -1, "abc", True):
            with self.subTest(equipment_id=equipment_id):
                with self.assertRaises(HTTPException) as context:
                    create_reservation(
                        self.session,
                        self.actor("student"),
                        equipment_id=equipment_id,
                        start_time=START,
                        end_time=END,
                        purpose="Invalid equipment",
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)

        with self.assertRaises(HTTPException) as context:
            create_reservation(
                self.session,
                self.actor("student"),
                equipment_id=99999,
                start_time=START,
                end_time=END,
                purpose="Missing equipment",
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 404)

    def test_pending_overlaps_are_allowed(self) -> None:
        first = self.add_reservation(start=START_UTC, end=END_UTC)
        second = self.add_reservation(
            user_key="researcher",
            start=START_UTC + timedelta(minutes=15),
            end=END_UTC + timedelta(minutes=15),
        )
        self.assertEqual(self.refresh(first).status, ReservationStatus.PENDING.value)
        self.assertEqual(self.refresh(second).status, ReservationStatus.PENDING.value)

    def test_approve_auto_rejects_overlapping_pending_with_shared_decision(self) -> None:
        target = self.add_reservation(start=START_UTC, end=END_UTC)
        overlapping = self.add_reservation(
            user_key="researcher",
            start=START_UTC + timedelta(minutes=30),
            end=END_UTC + timedelta(minutes=30),
        )
        adjacent = self.add_reservation(
            user_key="researcher",
            start=END_UTC,
            end=END_UTC + timedelta(hours=1),
        )
        earlier = self.add_reservation(
            user_key="researcher",
            start=START_UTC - timedelta(hours=1),
            end=START_UTC,
        )
        decision_at = NOW + timedelta(hours=1)

        result = approve_reservation(
            self.session,
            self.actor("laboran"),
            target,
            now=decision_at,
        )

        self.assertEqual(result.reservation.id, target)
        self.assertEqual(result.auto_rejected_ids, (overlapping,))
        self.assertEqual(result.decision_at, decision_at)

        approved = self.refresh(target)
        self.assertEqual(approved.status, ReservationStatus.APPROVED.value)
        self.assertEqual(approved.reviewed_by_id, self.user_ids["laboran"])
        self.assertEqual(approved.reviewed_at, decision_at)
        self.assertIsNone(approved.rejection_reason)

        rejected = self.refresh(overlapping)
        self.assertEqual(rejected.status, ReservationStatus.REJECTED.value)
        self.assertEqual(rejected.reviewed_by_id, self.user_ids["laboran"])
        self.assertEqual(rejected.reviewed_at, decision_at)
        self.assertIn("Automatically rejected", rejected.rejection_reason)
        self.assertIn(f"reservation #{target}", rejected.rejection_reason)
        self.assertIn("WIB", rejected.rejection_reason)

        self.assertEqual(self.refresh(adjacent).status, ReservationStatus.PENDING.value)
        self.assertEqual(self.refresh(earlier).status, ReservationStatus.PENDING.value)

    def test_approve_rejects_approved_overlap_and_allows_adjacent(self) -> None:
        self.add_reservation(status=ReservationStatus.APPROVED)
        overlapping = self.add_reservation(
            start=START_UTC + timedelta(minutes=30),
            end=END_UTC + timedelta(minutes=30),
        )
        with self.assertRaises(HTTPException) as context:
            approve_reservation(
                self.session,
                self.actor("laboran"),
                overlapping,
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 409)
        untouched = self.refresh(overlapping)
        self.assertEqual(untouched.status, ReservationStatus.PENDING.value)
        self.assertIsNone(untouched.reviewed_by_id)
        self.assertIsNone(untouched.reviewed_at)

        adjacent = self.add_reservation(
            start=END_UTC,
            end=END_UTC + timedelta(hours=1),
        )
        result = approve_reservation(
            self.session,
            self.actor("laboran"),
            adjacent,
            now=NOW,
        )
        self.assertEqual(result.reservation.status, ReservationStatus.APPROVED.value)

    def test_approval_authorization_and_scope(self) -> None:
        own = self.add_reservation(user_key="laboran")
        with self.assertRaises(HTTPException) as context:
            approve_reservation(self.session, self.actor("laboran"), own, now=NOW)
        self.assertEqual(context.exception.status_code, 403)
        self.assertEqual(self.refresh(own).status, ReservationStatus.PENDING.value)

        student_pending = self.add_reservation()
        for actor_key in ("admin", "student", "researcher"):
            with self.subTest(actor=actor_key):
                with self.assertRaises(HTTPException) as context:
                    approve_reservation(
                        self.session,
                        self.actor(actor_key),
                        student_pending,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 403)

        with self.assertRaises(HTTPException) as context:
            approve_reservation(
                self.session,
                self.actor("invalid_role"),
                student_pending,
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 401)

        lab_two_pending = self.add_reservation(
            equipment_key="eq_lab_2",
            user_key="researcher",
            start=START_UTC + timedelta(days=1),
            end=END_UTC + timedelta(days=1),
        )
        for actor_key in ("laboran", "unassigned_laboran"):
            with self.subTest(actor=actor_key):
                with self.assertRaises(HTTPException) as context:
                    approve_reservation(
                        self.session,
                        self.actor(actor_key),
                        lab_two_pending,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 404)

        with self.assertRaises(HTTPException) as context:
            approve_reservation(self.session, None, student_pending, now=NOW)
        self.assertEqual(context.exception.status_code, 401)

    def test_approve_requires_pending_status(self) -> None:
        for status in (
            ReservationStatus.APPROVED,
            ReservationStatus.REJECTED,
            ReservationStatus.CANCELLED,
            ReservationStatus.COMPLETED,
        ):
            reservation = self.add_reservation(
                start=START_UTC + timedelta(days=len(status.value)),
                end=END_UTC + timedelta(days=len(status.value)),
                status=status,
            )
            with self.subTest(status=status):
                with self.assertRaises(HTTPException) as context:
                    approve_reservation(
                        self.session,
                        self.actor("laboran"),
                        reservation,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 409)

    def test_approve_revalidates_equipment_state_inside_transaction(self) -> None:
        restricted_reservation = self.add_reservation(equipment_key="eq_lab_1")
        equipment = self.session.get(
            Equipment,
            self.equipment_ids["eq_lab_1"],
        )
        equipment.is_manually_restricted = True
        self.session.commit()

        with self.assertRaises(HTTPException) as context:
            approve_reservation(
                self.session,
                self.actor("laboran"),
                restricted_reservation,
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(
            self.refresh(restricted_reservation).status,
            ReservationStatus.PENDING.value,
        )

        archived_reservation = self.add_reservation(
            equipment_key="eq_lab_2",
            start=START_UTC + timedelta(days=1),
            end=END_UTC + timedelta(days=1),
        )
        lab_two_equipment = self.session.get(
            Equipment,
            self.equipment_ids["eq_lab_2"],
        )
        lab_two_equipment.archived_at = NOW
        lab_two_equipment.archived_by_id = self.user_ids["admin"]
        self.session.commit()

        with self.assertRaises(HTTPException) as context:
            approve_reservation(
                self.session,
                self.actor("laboran_b"),
                archived_reservation,
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 409)
        untouched = self.refresh(archived_reservation)
        self.assertEqual(untouched.status, ReservationStatus.PENDING.value)
        self.assertIsNone(untouched.reviewed_by_id)

    def test_reject_sets_reviewer_reason_and_supports_self_rejection(self) -> None:
        target = self.add_reservation()
        decision_at = NOW + timedelta(minutes=5)
        rejected = reject_reservation(
            self.session,
            self.actor("laboran"),
            target,
            reason="  Schedule conflict  ",
            now=decision_at,
        )
        stored = self.refresh(target)
        self.assertEqual(rejected.id, target)
        self.assertEqual(stored.status, ReservationStatus.REJECTED.value)
        self.assertEqual(stored.reviewed_by_id, self.user_ids["laboran"])
        self.assertEqual(stored.reviewed_at, decision_at)
        self.assertEqual(stored.rejection_reason, "Schedule conflict")

        own = self.add_reservation(
            user_key="laboran",
            start=START_UTC + timedelta(days=1),
            end=END_UTC + timedelta(days=1),
        )
        reject_reservation(
            self.session,
            self.actor("laboran"),
            own,
            reason="Self rejection allowed",
            now=NOW,
        )
        self.assertEqual(self.refresh(own).status, ReservationStatus.REJECTED.value)

    def test_reject_reason_validation_and_non_pending(self) -> None:
        for reason in ("", "   ", None, "r" * (MAX_REJECTION_REASON_LENGTH + 1)):
            with self.subTest(reason=reason):
                target = self.add_reservation(
                    start=START_UTC + timedelta(days=2),
                    end=END_UTC + timedelta(days=2),
                )
                with self.assertRaises(HTTPException) as context:
                    reject_reservation(
                        self.session,
                        self.actor("laboran"),
                        target,
                        reason=reason,
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 422)
                self.assertEqual(
                    self.refresh(target).status,
                    ReservationStatus.PENDING.value,
                )

        boundary = self.add_reservation(
            start=START_UTC + timedelta(days=3),
            end=END_UTC + timedelta(days=3),
        )
        accepted = reject_reservation(
            self.session,
            self.actor("laboran"),
            boundary,
            reason="r" * MAX_REJECTION_REASON_LENGTH,
            now=NOW,
        )
        self.assertEqual(len(accepted.rejection_reason), MAX_REJECTION_REASON_LENGTH)

        approved = self.add_reservation(
            start=START_UTC + timedelta(days=4),
            end=END_UTC + timedelta(days=4),
            status=ReservationStatus.APPROVED,
        )
        with self.assertRaises(HTTPException) as context:
            reject_reservation(
                self.session,
                self.actor("laboran"),
                approved,
                reason="Too late",
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 409)

    def test_reject_authorization_and_scope(self) -> None:
        target = self.add_reservation()
        for actor_key in ("admin", "student", "researcher"):
            with self.subTest(actor=actor_key):
                with self.assertRaises(HTTPException) as context:
                    reject_reservation(
                        self.session,
                        self.actor(actor_key),
                        target,
                        reason="No permission",
                        now=NOW,
                    )
                self.assertEqual(context.exception.status_code, 403)

        with self.assertRaises(HTTPException) as context:
            reject_reservation(
                self.session,
                self.actor("invalid_role"),
                target,
                reason="No permission",
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 401)

        lab_two = self.add_reservation(
            equipment_key="eq_lab_2",
            start=START_UTC + timedelta(days=1),
            end=END_UTC + timedelta(days=1),
        )
        with self.assertRaises(HTTPException) as context:
            reject_reservation(
                self.session,
                self.actor("laboran"),
                lab_two,
                reason="Out of scope",
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 404)

        with self.assertRaises(HTTPException) as context:
            reject_reservation(
                self.session,
                None,
                target,
                reason="Missing actor",
                now=NOW,
            )
        self.assertEqual(context.exception.status_code, 401)

    def test_cancel_only_own_pending_reservation(self) -> None:
        own = self.add_reservation()
        pending = self.refresh(own)
        pending.reviewed_by_id = self.user_ids["laboran"]
        pending.reviewed_at = NOW
        pending.rejection_reason = "stale"
        self.session.commit()

        cancelled = cancel_reservation(self.session, self.actor("student"), own)
        stored = self.refresh(own)
        self.assertEqual(cancelled.id, own)
        self.assertEqual(stored.status, ReservationStatus.CANCELLED.value)
        self.assertIsNone(stored.reviewed_by_id)
        self.assertIsNone(stored.reviewed_at)
        self.assertIsNone(stored.rejection_reason)

        other = self.add_reservation(
            user_key="researcher",
            start=START_UTC + timedelta(days=1),
            end=END_UTC + timedelta(days=1),
        )
        for actor_key in ("student", "admin"):
            with self.subTest(actor=actor_key):
                with self.assertRaises(HTTPException) as context:
                    cancel_reservation(self.session, self.actor(actor_key), other)
                self.assertEqual(context.exception.status_code, 404)
        self.assertEqual(self.refresh(other).status, ReservationStatus.PENDING.value)

        approved = self.add_reservation(
            start=START_UTC + timedelta(days=2),
            end=END_UTC + timedelta(days=2),
            status=ReservationStatus.APPROVED,
        )
        with self.assertRaises(HTTPException) as context:
            cancel_reservation(self.session, self.actor("student"), approved)
        self.assertEqual(context.exception.status_code, 409)

        with self.assertRaises(HTTPException) as context:
            cancel_reservation(self.session, None, own)
        self.assertEqual(context.exception.status_code, 401)

        invalid = self.add_reservation(
            user_key="invalid_role",
            start=START_UTC + timedelta(days=3),
            end=END_UTC + timedelta(days=3),
        )
        with self.assertRaises(HTTPException) as context:
            cancel_reservation(self.session, self.actor("invalid_role"), invalid)
        self.assertEqual(context.exception.status_code, 401)

    def test_transitions_require_clean_session(self) -> None:
        target = self.add_reservation()
        actor = self.actor("laboran")
        self.session.add(
            Laboratory(name="Uncommitted Lab", code="LAB-X", room_location="X")
        )
        with self.assertRaises(RuntimeError):
            approve_reservation(self.session, actor, target, now=NOW)
        self.session.rollback()
        self.assertEqual(self.refresh(target).status, ReservationStatus.PENDING.value)

    def test_approval_failure_rolls_back_all_status_and_reviewer_changes(self) -> None:
        target = self.add_reservation()
        overlapping = self.add_reservation(
            user_key="researcher",
            start=START_UTC + timedelta(minutes=30),
            end=END_UTC + timedelta(minutes=30),
        )
        with patch(
            "app.services.reservations.format_wib",
            side_effect=RuntimeError("formatting failed"),
        ):
            with self.assertRaises(RuntimeError):
                approve_reservation(
                    self.session,
                    self.actor("laboran"),
                    target,
                    now=NOW,
                )

        target_row = self.refresh(target)
        self.assertEqual(target_row.status, ReservationStatus.PENDING.value)
        self.assertIsNone(target_row.reviewed_by_id)
        self.assertIsNone(target_row.reviewed_at)
        self.assertIsNone(target_row.rejection_reason)

        overlap_row = self.refresh(overlapping)
        self.assertEqual(overlap_row.status, ReservationStatus.PENDING.value)
        self.assertIsNone(overlap_row.reviewed_by_id)
        self.assertIsNone(overlap_row.reviewed_at)
        self.assertIsNone(overlap_row.rejection_reason)

    def test_create_translates_lock_errors_to_409(self) -> None:
        lock_error = OperationalError(
            "INSERT INTO reservations",
            {},
            Exception("database is locked"),
        )
        with patch.object(self.session, "commit", side_effect=lock_error):
            with self.assertRaises(HTTPException) as context:
                self.create()
        self.assertEqual(context.exception.status_code, 409)
        self.assertEqual(context.exception.detail, LOCK_BUSY_MESSAGE)
        self.assertEqual(
            self.session.scalar(select(Reservation).limit(1)),
            None,
        )

    def test_non_lock_operational_errors_are_not_masked(self) -> None:
        other_error = OperationalError(
            "INSERT INTO reservations",
            {},
            Exception("disk I/O error"),
        )
        with patch.object(self.session, "commit", side_effect=other_error):
            with self.assertRaises(OperationalError):
                self.create()


if __name__ == "__main__":
    unittest.main()
