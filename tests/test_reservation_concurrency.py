import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import select, text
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
    approve_reservation,
)


NOW = datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc)
START = datetime(2027, 1, 1, 2, 0, tzinfo=timezone.utc)
END = START + timedelta(hours=1)


class ReservationConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "reservations-concurrency.db"
        self.engine = create_database_engine(f"sqlite:///{database_path}")
        Base.metadata.create_all(self.engine)
        self._seed()

    def tearDown(self) -> None:
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _seed(self) -> None:
        with Session(self.engine) as session:
            laboratory = Laboratory(
                name="Concurrency Laboratory",
                code="LAB-CONC",
                room_location="Room C",
            )
            other_laboratory = Laboratory(
                name="Other Laboratory",
                code="LAB-OTHER",
                room_location="Room O",
            )
            session.add_all([laboratory, other_laboratory])
            session.flush()

            users = {
                "laboran": User(
                    name="laboran",
                    email="laboran@concurrency.test",
                    password_hash="not-used-by-concurrency-tests",
                    role=UserRole.LAB_ASSISTANT,
                ),
                "student": User(
                    name="student",
                    email="student@concurrency.test",
                    password_hash="not-used-by-concurrency-tests",
                    role=UserRole.STUDENT,
                ),
                "researcher": User(
                    name="researcher",
                    email="researcher@concurrency.test",
                    password_hash="not-used-by-concurrency-tests",
                    role=UserRole.RESEARCHER,
                ),
            }
            session.add_all(users.values())
            session.flush()
            session.add(
                UserLaboratory(
                    user_id=users["laboran"].id,
                    laboratory_id=laboratory.id,
                )
            )

            equipment = Equipment(
                laboratory_id=laboratory.id,
                asset_code="EQ-CONC-1",
                name="Concurrency Analyzer",
                storage_location="Bench C",
                condition=EquipmentCondition.GOOD.value,
                operational_status=OperationalStatus.AVAILABLE.value,
            )
            other_equipment = Equipment(
                laboratory_id=other_laboratory.id,
                asset_code="EQ-OTHER-1",
                name="Other Analyzer",
                storage_location="Bench O",
                condition=EquipmentCondition.GOOD.value,
                operational_status=OperationalStatus.AVAILABLE.value,
            )
            session.add_all([equipment, other_equipment])
            session.commit()

            self.user_ids = {key: user.id for key, user in users.items()}
            self.equipment_ids = {
                "main": equipment.id,
                "other": other_equipment.id,
            }

    def add_pending(
        self,
        *,
        equipment_key: str = "main",
        user_key: str = "student",
        start: datetime = START,
        end: datetime = END,
    ) -> int:
        with Session(self.engine) as session:
            reservation = Reservation(
                equipment_id=self.equipment_ids[equipment_key],
                user_id=self.user_ids[user_key],
                start_time=start,
                end_time=end,
                purpose="Concurrency test reservation",
                status=ReservationStatus.PENDING.value,
            )
            session.add(reservation)
            session.commit()
            return reservation.id

    def snapshot(self, reservation_ids: list[int]) -> dict[int, dict[str, object]]:
        with Session(self.engine) as session:
            rows = list(
                session.scalars(
                    select(Reservation).where(Reservation.id.in_(reservation_ids))
                )
            )
            return {
                row.id: {
                    "status": row.status,
                    "reviewed_by_id": row.reviewed_by_id,
                    "reviewed_at": row.reviewed_at,
                    "rejection_reason": row.rejection_reason,
                }
                for row in rows
            }

    def run_approvals(
        self,
        targets: list[int],
        *,
        actor_key: str,
        barrier: threading.Barrier | None = None,
    ) -> list[tuple]:
        outcomes: list[tuple] = []

        def worker(reservation_id: int) -> None:
            with Session(self.engine) as session:
                actor = session.get(User, self.user_ids[actor_key])
                if barrier is not None:
                    barrier.wait(timeout=5)
                try:
                    result = approve_reservation(
                        session,
                        actor,
                        reservation_id,
                        now=NOW,
                    )
                    outcomes.append(
                        (
                            "ok",
                            reservation_id,
                            result.reservation.status,
                            result.reservation.reviewed_by_id,
                            result.reservation.reviewed_at,
                            result.auto_rejected_ids,
                            result.decision_at,
                        )
                    )
                except HTTPException as exc:
                    outcomes.append(("http", reservation_id, exc.status_code))
                except Exception as exc:  # pragma: no cover - diagnostic guard
                    outcomes.append(("error", reservation_id, repr(exc)))

        threads = [
            threading.Thread(target=worker, args=(target,), daemon=True)
            for target in targets
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)
        for thread in threads:
            self.assertFalse(thread.is_alive(), "Approval thread did not finish")
        self.assertEqual(len(outcomes), len(targets))
        return outcomes

    def test_competing_overlapping_approvals_cannot_both_succeed(self) -> None:
        first = self.add_pending(user_key="student", start=START, end=END)
        second = self.add_pending(
            user_key="researcher",
            start=START + timedelta(minutes=15),
            end=END + timedelta(minutes=15),
        )
        barrier = threading.Barrier(2)

        outcomes = self.run_approvals(
            [first, second],
            actor_key="laboran",
            barrier=barrier,
        )

        successes = [item for item in outcomes if item[0] == "ok"]
        conflicts = [item for item in outcomes if item[0] == "http"]
        self.assertEqual(len(successes), 1, outcomes)
        self.assertEqual(len(conflicts), 1, outcomes)
        self.assertEqual(conflicts[0][2], 409)

        winner = successes[0]
        winner_id = winner[1]
        loser_id = second if winner_id == first else first
        self.assertEqual(winner[2], ReservationStatus.APPROVED.value)
        self.assertEqual(winner[3], self.user_ids["laboran"])
        self.assertEqual(winner[4], NOW)
        self.assertEqual(winner[6], NOW)
        self.assertEqual(winner[5], (loser_id,))

        snapshot = self.snapshot([first, second])
        self.assertEqual(
            snapshot[winner_id]["status"],
            ReservationStatus.APPROVED.value,
        )
        self.assertEqual(
            snapshot[loser_id]["status"],
            ReservationStatus.REJECTED.value,
        )
        for reservation_id in (first, second):
            self.assertEqual(
                snapshot[reservation_id]["reviewed_by_id"],
                self.user_ids["laboran"],
            )
            self.assertEqual(snapshot[reservation_id]["reviewed_at"], NOW)
        self.assertIn(
            "Automatically rejected",
            snapshot[loser_id]["rejection_reason"],
        )
        self.assertIsNone(snapshot[winner_id]["rejection_reason"])

    def test_non_overlapping_approvals_can_both_succeed(self) -> None:
        first = self.add_pending(
            user_key="student",
            start=START,
            end=START + timedelta(hours=1),
        )
        second = self.add_pending(
            user_key="researcher",
            start=START + timedelta(hours=2),
            end=START + timedelta(hours=3),
        )
        barrier = threading.Barrier(2)

        outcomes = self.run_approvals(
            [first, second],
            actor_key="laboran",
            barrier=barrier,
        )

        self.assertTrue(all(item[0] == "ok" for item in outcomes), outcomes)
        snapshot = self.snapshot([first, second])
        for reservation_id in (first, second):
            self.assertEqual(
                snapshot[reservation_id]["status"],
                ReservationStatus.APPROVED.value,
            )
            self.assertEqual(
                snapshot[reservation_id]["reviewed_by_id"],
                self.user_ids["laboran"],
            )
            self.assertEqual(snapshot[reservation_id]["reviewed_at"], NOW)

    def test_adjacent_reservations_can_both_succeed(self) -> None:
        first = self.add_pending(
            user_key="student",
            start=START,
            end=END,
        )
        second = self.add_pending(
            user_key="researcher",
            start=END,
            end=END + timedelta(hours=1),
        )
        outcomes = self.run_approvals([first, second], actor_key="laboran")
        self.assertTrue(all(item[0] == "ok" for item in outcomes), outcomes)

        snapshot = self.snapshot([first, second])
        self.assertEqual(
            snapshot[first]["status"],
            ReservationStatus.APPROVED.value,
        )
        self.assertEqual(
            snapshot[second]["status"],
            ReservationStatus.APPROVED.value,
        )
        self.assertIsNone(snapshot[second]["rejection_reason"])

    def test_approval_waits_for_competing_write_lock(self) -> None:
        target = self.add_pending(user_key="student", start=START, end=END)
        control = Session(self.engine)
        started = threading.Event()
        outcomes: list[tuple] = []

        def worker() -> None:
            with Session(self.engine) as session:
                actor = session.get(User, self.user_ids["laboran"])
                started.set()
                try:
                    result = approve_reservation(
                        session,
                        actor,
                        target,
                        now=NOW,
                    )
                    outcomes.append(("ok", result.reservation.status))
                except Exception as exc:  # pragma: no cover - diagnostic guard
                    outcomes.append(("error", repr(exc)))

        try:
            control.connection().exec_driver_sql("BEGIN IMMEDIATE")
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            self.assertTrue(started.wait(timeout=5))
            thread.join(timeout=0.3)
            self.assertTrue(
                thread.is_alive(),
                "Approval did not wait for the competing write lock",
            )
            control.rollback()
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        finally:
            control.rollback()
            control.close()

        self.assertEqual(outcomes, [("ok", ReservationStatus.APPROVED.value)])
        snapshot = self.snapshot([target])
        self.assertEqual(
            snapshot[target]["status"],
            ReservationStatus.APPROVED.value,
        )

    def test_lock_contention_translates_to_409(self) -> None:
        target = self.add_pending(user_key="student", start=START, end=END)
        control = Session(self.engine)
        worker = Session(self.engine)
        try:
            worker.execute(text("PRAGMA busy_timeout=0"))
            control.connection().exec_driver_sql("BEGIN IMMEDIATE")
            actor = worker.get(User, self.user_ids["laboran"])
            with self.assertRaises(HTTPException) as context:
                approve_reservation(worker, actor, target, now=NOW)
            self.assertEqual(context.exception.status_code, 409)
            self.assertEqual(context.exception.detail, LOCK_BUSY_MESSAGE)
        finally:
            worker.close()
            control.rollback()
            control.close()

        snapshot = self.snapshot([target])
        self.assertEqual(snapshot[target]["status"], ReservationStatus.PENDING.value)
        self.assertIsNone(snapshot[target]["reviewed_by_id"])
        self.assertIsNone(snapshot[target]["reviewed_at"])
        self.assertIsNone(snapshot[target]["rejection_reason"])

    def test_failed_transaction_leaves_no_partial_changes(self) -> None:
        target = self.add_pending(user_key="student", start=START, end=END)
        overlapping = self.add_pending(
            user_key="researcher",
            start=START + timedelta(minutes=30),
            end=END + timedelta(minutes=30),
        )
        with patch(
            "app.services.reservations.format_wib",
            side_effect=RuntimeError("simulated formatting failure"),
        ):
            with self.assertRaises(RuntimeError):
                with Session(self.engine) as session:
                    actor = session.get(User, self.user_ids["laboran"])
                    approve_reservation(session, actor, target, now=NOW)

        snapshot = self.snapshot([target, overlapping])
        for reservation_id in (target, overlapping):
            self.assertEqual(
                snapshot[reservation_id]["status"],
                ReservationStatus.PENDING.value,
            )
            self.assertIsNone(snapshot[reservation_id]["reviewed_by_id"])
            self.assertIsNone(snapshot[reservation_id]["reviewed_at"])
            self.assertIsNone(snapshot[reservation_id]["rejection_reason"])

    def test_scope_is_rechecked_against_a_file_backed_database(self) -> None:
        target = self.add_pending(
            equipment_key="other",
            user_key="researcher",
            start=START,
            end=END,
        )
        with Session(self.engine) as session:
            actor = session.get(User, self.user_ids["laboran"])
            with self.assertRaises(HTTPException) as context:
                approve_reservation(session, actor, target, now=NOW)
            self.assertEqual(context.exception.status_code, 404)
        self.assertEqual(
            self.snapshot([target])[target]["status"],
            ReservationStatus.PENDING.value,
        )


if __name__ == "__main__":
    unittest.main()
