import asyncio
from datetime import date, datetime, timedelta, timezone
import importlib
import itertools
import unittest

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import app.models
from app.core.database import Base, UTCDateTime
from app.models import (
    Equipment,
    EquipmentIncident,
    IncidentLog,
    Laboratory,
    Reagent,
    RepairProposal,
    Reservation,
    User,
    UserLaboratory,
    UserRole,
)


class Sprint1BCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self._fixture_ids = itertools.count(1)
        self.engine = create_engine("sqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _record) -> None:
            connection.execute("PRAGMA foreign_keys=ON")

        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self) -> None:
        self.engine.dispose()

    def make_lab(self, session: Session, code: str | None = None) -> Laboratory:
        code = code or f"LAB-{next(self._fixture_ids)}"
        lab = Laboratory(name="Test Lab", code=code, room_location="Room 1")
        session.add(lab)
        session.flush()
        return lab

    def make_user(self, session: Session, email: str | None = None) -> User:
        email = email or f"student-{next(self._fixture_ids)}@example.test"
        user = User(
            name="Test User",
            email=email,
            password_hash="not-a-real-password-hash",
            role=UserRole.STUDENT,
        )
        session.add(user)
        session.flush()
        return user

    def make_equipment(
        self,
        session: Session,
        lab: Laboratory,
        code: str | None = None,
    ) -> Equipment:
        code = code or f"EQ-{next(self._fixture_ids)}"
        equipment = Equipment(
            laboratory=lab,
            asset_code=code,
            name="Test Equipment",
            storage_location="Bench 1",
        )
        session.add(equipment)
        session.flush()
        return equipment

    def make_incident(
        self,
        session: Session,
        equipment: Equipment,
        lab: Laboratory,
        reporter: User,
    ) -> EquipmentIncident:
        incident = EquipmentIncident(
            equipment=equipment,
            laboratory=lab,
            reported_by=reporter,
            incident_date=datetime.now(timezone.utc),
            description="Test incident",
        )
        session.add(incident)
        session.flush()
        return incident

    def make_reservation(
        self,
        session: Session,
        equipment: Equipment,
        user: User,
        start_time: datetime | None = None,
    ) -> Reservation:
        start_time = start_time or datetime.now(timezone.utc) + timedelta(days=1)
        reservation = Reservation(
            equipment=equipment,
            user=user,
            start_time=start_time,
            end_time=start_time + timedelta(hours=1),
            purpose="Test reservation",
        )
        session.add(reservation)
        session.flush()
        return reservation

    def assert_delete_restricted(
        self,
        parent_model: type,
        parent_id: int,
        child_model: type,
        child_id: int,
        *,
        orm_delete: bool,
    ) -> None:
        with self.Session() as session:
            with self.assertRaises(IntegrityError):
                if orm_delete:
                    parent = session.get(parent_model, parent_id)
                    self.assertIsNotNone(parent)
                    session.delete(parent)
                else:
                    session.execute(
                        text(f"DELETE FROM {parent_model.__tablename__} WHERE id = :id"),
                        {"id": parent_id},
                    )
                session.commit()
            session.rollback()
            self.assertIsNotNone(session.get(parent_model, parent_id))
            self.assertIsNotNone(session.get(child_model, child_id))

    def test_utc_datetime_normalization_and_ordering(self) -> None:
        first = datetime(2026, 11, 10, 2, 0, tzinfo=timezone.utc)
        second_wib = datetime(2026, 11, 10, 10, 0, tzinfo=timezone(timedelta(hours=7)))
        with self.Session() as session:
            lab = self.make_lab(session)
            user = self.make_user(session)
            equipment = self.make_equipment(session, lab)
            self.make_reservation(session, equipment, user, first)
            self.make_reservation(session, equipment, user, second_wib)
            session.commit()

            retrieved = session.scalars(
                select(Reservation).order_by(Reservation.start_time)
            ).all()
            self.assertEqual(len(retrieved), 2)
            self.assertEqual(retrieved[0].start_time, first)
            self.assertEqual(retrieved[1].start_time, second_wib.astimezone(timezone.utc))
            self.assertEqual(retrieved[0].start_time.tzinfo, timezone.utc)
            self.assertEqual(retrieved[1].start_time.tzinfo, timezone.utc)
            self.assertLess(retrieved[0].start_time, retrieved[1].start_time)
            self.assertIsInstance(
                retrieved[0].start_time < datetime.now(timezone.utc), bool
            )

            utc_type = UTCDateTime()
            self.assertIsNone(utc_type.process_bind_param(None, self.engine.dialect))
            self.assertIsNone(utc_type.process_result_value(None, self.engine.dialect))
            with self.assertRaisesRegex(ValueError, "timezone-aware"):
                utc_type.process_bind_param(datetime(2026, 11, 10), self.engine.dialect)

    def test_equipment_delete_restricted_by_reservation_and_incident(self) -> None:
        for orm_delete in (False, True):
            with self.subTest(child="reservation", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    user = self.make_user(session)
                    equipment = self.make_equipment(session, lab)
                    reservation = self.make_reservation(session, equipment, user)
                    session.commit()
                    ids = equipment.id, reservation.id
                self.assert_delete_restricted(
                    Equipment, ids[0], Reservation, ids[1], orm_delete=orm_delete
                )

            with self.subTest(child="incident", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    user = self.make_user(session)
                    equipment = self.make_equipment(session, lab)
                    incident = self.make_incident(session, equipment, lab, user)
                    session.commit()
                    ids = equipment.id, incident.id
                self.assert_delete_restricted(
                    Equipment, ids[0], EquipmentIncident, ids[1], orm_delete=orm_delete
                )

    def test_laboratory_delete_restricted_by_equipment_and_reagent(self) -> None:
        for orm_delete in (False, True):
            with self.subTest(child="equipment", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    equipment = self.make_equipment(session, lab)
                    session.commit()
                    ids = lab.id, equipment.id
                self.assert_delete_restricted(
                    Laboratory, ids[0], Equipment, ids[1], orm_delete=orm_delete
                )

            with self.subTest(child="reagent", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    reagent = Reagent(
                        laboratory=lab,
                        name="Test Reagent",
                        batch_number="B-1",
                        quantity=1,
                        unit="mL",
                        min_threshold=0,
                        storage_location="Cabinet 1",
                        expiration_date=date(2027, 1, 1),
                    )
                    session.add(reagent)
                    session.commit()
                    ids = lab.id, reagent.id
                self.assert_delete_restricted(
                    Laboratory, ids[0], Reagent, ids[1], orm_delete=orm_delete
                )

    def test_user_delete_restricted_by_reservation_and_reported_incident(self) -> None:
        for orm_delete in (False, True):
            with self.subTest(child="reservation", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    user = self.make_user(session)
                    equipment = self.make_equipment(session, lab)
                    reservation = self.make_reservation(session, equipment, user)
                    session.commit()
                    ids = user.id, reservation.id
                self.assert_delete_restricted(
                    User, ids[0], Reservation, ids[1], orm_delete=orm_delete
                )

            with self.subTest(child="reported incident", orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    user = self.make_user(session)
                    equipment = self.make_equipment(session, lab)
                    incident = self.make_incident(session, equipment, lab, user)
                    session.commit()
                    ids = user.id, incident.id
                self.assert_delete_restricted(
                    User, ids[0], EquipmentIncident, ids[1], orm_delete=orm_delete
                )

    def test_required_audit_authors_are_restricted(self) -> None:
        for child_model in (IncidentLog, RepairProposal):
            for orm_delete in (False, True):
                with self.subTest(child=child_model.__name__, orm_delete=orm_delete):
                    with self.Session() as session:
                        lab = self.make_lab(session)
                        reporter = self.make_user(session)
                        author = self.make_user(session)
                        equipment = self.make_equipment(session, lab)
                        incident = self.make_incident(session, equipment, lab, reporter)
                        if child_model is IncidentLog:
                            child = IncidentLog(
                                incident=incident,
                                actor=author,
                                action_type="REPORTED",
                                summary="Test log",
                            )
                        else:
                            child = RepairProposal(
                                incident=incident,
                                created_by=author,
                                proposal_notes="Test proposal",
                            )
                        session.add(child)
                        session.commit()
                        ids = author.id, child.id
                    self.assert_delete_restricted(
                        User, ids[0], child_model, ids[1], orm_delete=orm_delete
                    )

    def test_incident_deletion_cascades_logs_and_proposals(self) -> None:
        for orm_delete in (False, True):
            with self.subTest(orm_delete=orm_delete):
                with self.Session() as session:
                    lab = self.make_lab(session)
                    user = self.make_user(session)
                    equipment = self.make_equipment(session, lab)
                    incident = self.make_incident(session, equipment, lab, user)
                    log = IncidentLog(
                        incident=incident,
                        actor=user,
                        action_type="REPORTED",
                        summary="Test log",
                    )
                    proposal = RepairProposal(
                        incident=incident,
                        created_by=user,
                        proposal_notes="Test proposal",
                    )
                    session.add_all((log, proposal))
                    session.commit()
                    incident_id, log_id, proposal_id = incident.id, log.id, proposal.id

                with self.Session() as session:
                    if orm_delete:
                        incident = session.get(EquipmentIncident, incident_id)
                        self.assertIsNotNone(incident)
                        session.delete(incident)
                    else:
                        session.execute(
                            text("DELETE FROM equipment_incidents WHERE id = :id"),
                            {"id": incident_id},
                        )
                    session.commit()
                    self.assertIsNone(session.get(EquipmentIncident, incident_id))
                    self.assertIsNone(session.get(IncidentLog, log_id))
                    self.assertIsNone(session.get(RepairProposal, proposal_id))

    def test_model_registration_constraints_and_sqlite_foreign_keys(self) -> None:
        expected_tables = {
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
        self.assertEqual(set(Base.metadata.tables), expected_tables)
        for table in Base.metadata.tables.values():
            for column in table.columns:
                if column.type.python_type is datetime:
                    self.assertIsInstance(column.type, UTCDateTime, column.name)
        for module_name in (
            "laboratory",
            "user",
            "equipment",
            "reagent",
            "reservation",
            "incident",
            "enums",
        ):
            importlib.import_module(f"app.models.{module_name}")
        with self.engine.connect() as connection:
            self.assertEqual(connection.scalar(text("PRAGMA foreign_keys")), 1)

        with self.Session() as session:
            lab = self.make_lab(session)
            user = self.make_user(session)
            equipment = self.make_equipment(session, lab)
            session.add(UserLaboratory(user=user, laboratory=lab))
            session.commit()
            lab_id, user_id = lab.id, user.id
            equipment_id = equipment.id

            duplicate_records = (
                Laboratory(name="Duplicate", code=lab.code, room_location="Room 2"),
                User(name="Duplicate", email=user.email, password_hash="x", role=UserRole.STUDENT),
                Equipment(
                    laboratory_id=lab_id,
                    asset_code=equipment.asset_code,
                    name="Duplicate",
                    storage_location="x",
                ),
                UserLaboratory(user_id=user_id, laboratory_id=lab_id),
            )
            for record in duplicate_records:
                session.add(record)
                with self.assertRaises(IntegrityError):
                    session.commit()
                session.rollback()

            reservation = Reservation(
                equipment=equipment,
                user=user,
                start_time=datetime.now(timezone.utc),
                end_time=datetime.now(timezone.utc) - timedelta(minutes=1),
                purpose="Invalid time window",
            )
            session.add(reservation)
            with self.assertRaises(IntegrityError):
                session.commit()
            session.rollback()

    def test_health_and_home_routes_return_200(self) -> None:
        from app.core.config import Settings
        from app.factory import create_app

        test_settings = Settings(
            _env_file=None,
            SECRET_KEY="LabTrack-test-session-key-2026-11-10-abcdef",
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT="development",
        )
        app = create_app(test_settings, self.engine)

        async def get_status(path: str) -> int:
            messages = []

            async def receive() -> dict:
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message: dict) -> None:
                messages.append(message)

            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "root_path": "",
                "headers": [(b"host", b"testserver")],
                "server": ("testserver", 80),
                "client": ("testclient", 50000),
            }
            await app(scope, receive, send)
            return next(
                message["status"]
                for message in messages
                if message["type"] == "http.response.start"
            )

        self.assertEqual(asyncio.run(get_status("/health")), 200)
        self.assertEqual(asyncio.run(get_status("/")), 200)


if __name__ == "__main__":
    unittest.main()