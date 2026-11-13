"""Shared fixture for Sprint 6 tests: a migrated, seeded, file-backed demo database."""

from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import create_database_engine
from app.core.timezone import format_wib_input
from app.factory import create_app
from app.models import (
    Equipment,
    Laboratory,
    Reservation,
    ReservationStatus,
    User,
    UserLaboratory,
    UserRole,
)
from seed_data import create_seed_engine, seed_database
from tests.test_reservation_routes import ASGIClient


TEST_SECRET_KEY = "LabTrack-test-sprint6-dashboard-key-2026-11-13"
TEST_DEMO_PASSWORD = "local-sprint6-password-not-for-use"
CSRF_INPUT_PATTERN = re.compile(rb'name=["\']csrf_token["\'] value="([^"]+)"')


class SeededAppTestCase(unittest.TestCase):
    """Builds an app over a migrated SQLite file seeded with the demo dataset."""

    demo_reset_enabled = False

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.database_path = Path(self._tmp.name) / "labtrack-sprint6-demo.db"
        self.database_url = f"sqlite:///{self.database_path}"

        seed_engine = create_seed_engine(self.database_url)
        try:
            seed_database(seed_engine, TEST_DEMO_PASSWORD)
        finally:
            seed_engine.dispose()

        self.settings = Settings(
            _env_file=None,
            SECRET_KEY=TEST_SECRET_KEY,
            DATABASE_URL=self.database_url,
            ENVIRONMENT="development",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
            DEMO_RESET_ENABLED=self.demo_reset_enabled,
        )
        self.engine = create_database_engine(self.database_url)
        self.app = create_app(self.settings, self.engine)
        self.app.add_api_route(
            "/_test/identity",
            self._set_test_identity,
            methods=["POST"],
        )
        self.client = ASGIClient(self.app)

        with self.session() as db:
            self.user_ids = {
                user.email.split("@")[0]: user.id
                for user in db.scalars(select(User)).all()
            }
            self.lab_ids = {
                lab.code: lab.id for lab in db.scalars(select(Laboratory)).all()
            }
            self.equipment_ids = {
                item.asset_code: item.id for item in db.scalars(select(Equipment)).all()
            }

    def tearDown(self) -> None:
        self.engine.dispose()
        self._tmp.cleanup()

    async def _set_test_identity(self, request: Request):
        form = await request.form()
        request.session.clear()
        request.session["user_id"] = int(form["user_id"])
        return PlainTextResponse("session set")

    def session(self):
        return self.app.state.session_factory()

    def fetch(self, method: str, path: str, form: dict | None = None):
        return asyncio.run(self.client.request(method, path, form))

    def login_as(self, key: str) -> None:
        status, _, _ = self.fetch(
            "POST",
            "/_test/identity",
            {"user_id": str(self.user_ids[key])},
        )
        self.assertEqual(status, 200)

    def csrf_from(self, body: bytes) -> str:
        match = CSRF_INPUT_PATTERN.search(body)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def get_user(self, db, key: str) -> User:
        return db.get(User, self.user_ids[key])

    def add_user(
        self,
        key: str,
        role: UserRole,
        lab_codes: tuple[str, ...] = (),
    ) -> int:
        with self.session() as db:
            user = User(
                name=f"Extra {key}",
                email=f"{key}@sprint6.test",
                password_hash="not-used",
                role=role.value,
            )
            db.add(user)
            db.flush()
            for code in lab_codes:
                db.add(UserLaboratory(user_id=user.id, laboratory_id=self.lab_ids[code]))
            db.commit()
            self.user_ids[key] = user.id
            return user.id

    def add_reservation(
        self,
        asset_code: str,
        user_key: str,
        status: ReservationStatus,
        *,
        start_offset: timedelta,
        hours: int = 2,
    ) -> int:
        start = (
            datetime.now(timezone.utc).replace(second=0, microsecond=0)
            + start_offset
        )
        with self.session() as db:
            reservation = Reservation(
                equipment_id=self.equipment_ids[asset_code],
                user_id=self.user_ids[user_key],
                start_time=start,
                end_time=start + timedelta(hours=hours),
                purpose=f"Sprint 6 {status.value.lower()} booking",
                status=status.value,
            )
            db.add(reservation)
            db.commit()
            return reservation.id


def past_wib(hours: int = 2) -> str:
    return format_wib_input(datetime.now(timezone.utc) - timedelta(hours=hours))
