import asyncio
import re
import unittest
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.core.timezone import format_wib, format_wib_input, parse_wib_datetime
from app.factory import create_app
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


TEST_SECRET_KEY = "LabTrack-test-reservation-routes-key-2026-11-12"
CSRF_INPUT_PATTERN = re.compile(rb'name="csrf_token" value="([^"]+)"')


class ASGIClient:
    def __init__(self, app):
        self.app = app
        self.cookies: dict[str, str] = {}

    async def request(self, method: str, path: str, form: dict | None = None):
        parsed = urlsplit(path)
        body = urlencode(form or {}).encode("utf-8") if method == "POST" else b""
        headers = [(b"host", b"testserver")]
        if self.cookies:
            cookie_header = "; ".join(
                f"{name}={value}" for name, value in self.cookies.items()
            )
            headers.append((b"cookie", cookie_header.encode("ascii")))
        if method == "POST":
            headers.extend(
                [
                    (b"content-type", b"application/x-www-form-urlencoded"),
                    (b"content-length", str(len(body)).encode("ascii")),
                ]
            )

        messages = []
        request_sent = False

        async def receive():
            nonlocal request_sent
            if request_sent:
                return {"type": "http.disconnect"}
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed.path,
            "raw_path": parsed.path.encode("ascii"),
            "query_string": parsed.query.encode("ascii"),
            "root_path": "",
            "headers": headers,
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
        }
        await self.app(scope, receive, send)
        start = next(item for item in messages if item["type"] == "http.response.start")
        response_headers = dict(start["headers"])
        set_cookie = response_headers.get(b"set-cookie")
        if set_cookie:
            parsed_cookies = SimpleCookie()
            parsed_cookies.load(set_cookie.decode("latin-1"))
            for name, morsel in parsed_cookies.items():
                self.cookies[name] = morsel.value
        response_body = b"".join(
            item.get("body", b"")
            for item in messages
            if item["type"] == "http.response.body"
        )
        return start["status"], response_headers, response_body


class ReservationRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = Settings(
            _env_file=None,
            SECRET_KEY=TEST_SECRET_KEY,
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT="development",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
        )
        self.engine = create_database_engine(settings.DATABASE_URL)
        Base.metadata.create_all(self.engine)
        self.app = create_app(settings, self.engine)
        self.app.add_api_route(
            "/_test/identity",
            self.set_test_identity,
            methods=["POST"],
        )
        self.seed_records()
        self.client = ASGIClient(self.app)

    def tearDown(self) -> None:
        self.engine.dispose()

    async def set_test_identity(self, request: Request):
        form = await request.form()
        request.session.clear()
        raw_user_id = form.get("user_id")
        if isinstance(raw_user_id, str):
            try:
                request.session["user_id"] = int(raw_user_id)
            except ValueError:
                request.session["user_id"] = raw_user_id
        return PlainTextResponse("session set")

    def seed_records(self) -> None:
        base = datetime.now(timezone.utc).replace(
            second=0,
            microsecond=0,
        ) + timedelta(days=10)
        self.base = base

        with self.app.state.session_factory() as session:
            laboratories = {
                "a": Laboratory(
                    name="Laboratory A",
                    code="LAB-A",
                    room_location="Room A",
                ),
                "b": Laboratory(
                    name="Laboratory B",
                    code="LAB-B",
                    room_location="Room B",
                ),
            }
            session.add_all(laboratories.values())
            session.flush()

            roles = {
                "admin": UserRole.ADMIN,
                "laboran": UserRole.LAB_ASSISTANT,
                "unassigned_laboran": UserRole.LAB_ASSISTANT,
                "student": UserRole.STUDENT,
                "researcher": UserRole.RESEARCHER,
            }
            users = {
                key: User(
                    name=key,
                    email=f"{key}@reservation-route.test",
                    password_hash="not-used-by-reservation-route-tests",
                    role=role,
                )
                for key, role in roles.items()
            }
            session.add_all(users.values())
            session.flush()
            session.add(
                UserLaboratory(
                    user_id=users["laboran"].id,
                    laboratory_id=laboratories["a"].id,
                )
            )

            equipment = {
                "active_a": Equipment(
                    laboratory_id=laboratories["a"].id,
                    asset_code="EQ-A-001",
                    name="Active Analyzer A",
                    storage_location="Bench A",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                ),
                "active_b": Equipment(
                    laboratory_id=laboratories["b"].id,
                    asset_code="EQ-B-001",
                    name="Active Analyzer B",
                    storage_location="Bench B",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                ),
                "restricted_a": Equipment(
                    laboratory_id=laboratories["a"].id,
                    asset_code="EQ-A-RESTRICTED",
                    name="Restricted Analyzer",
                    storage_location="Bench A",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                    is_manually_restricted=True,
                ),
                "maintenance_a": Equipment(
                    laboratory_id=laboratories["a"].id,
                    asset_code="EQ-A-MAINT",
                    name="Maintenance Analyzer",
                    storage_location="Bench A",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.UNDER_MAINTENANCE.value,
                ),
                "archived_a": Equipment(
                    laboratory_id=laboratories["a"].id,
                    asset_code="EQ-A-ARCHIVED",
                    name="Archived Analyzer",
                    storage_location="Bench A",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                    archived_at=base - timedelta(days=1),
                    archived_by_id=users["admin"].id,
                ),
                "archive_target": Equipment(
                    laboratory_id=laboratories["a"].id,
                    asset_code="EQ-A-ARCHIVE-TARGET",
                    name="Archive Target Analyzer",
                    storage_location="Bench A",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                ),
            }
            session.add_all(equipment.values())
            session.flush()

            def add_reservation(
                equipment_key: str,
                user_key: str,
                start: datetime,
                end: datetime,
                status: ReservationStatus,
                purpose: str,
            ) -> Reservation:
                reservation = Reservation(
                    equipment_id=equipment[equipment_key].id,
                    user_id=users[user_key].id,
                    start_time=start,
                    end_time=end,
                    purpose=purpose,
                    status=status.value,
                )
                session.add(reservation)
                return reservation

            reservations = {
                "student_pending_a": add_reservation(
                    "active_a",
                    "student",
                    base,
                    base + timedelta(hours=1),
                    ReservationStatus.PENDING,
                    "Student pending request",
                ),
                "researcher_pending_a": add_reservation(
                    "active_a",
                    "researcher",
                    base + timedelta(minutes=30),
                    base + timedelta(minutes=90),
                    ReservationStatus.PENDING,
                    "Researcher overlapping request",
                ),
                "student_pending_b": add_reservation(
                    "active_b",
                    "student",
                    base + timedelta(hours=2),
                    base + timedelta(hours=3),
                    ReservationStatus.PENDING,
                    "Student lab B request",
                ),
                "approved_a": add_reservation(
                    "active_a",
                    "researcher",
                    base + timedelta(hours=3),
                    base + timedelta(hours=4),
                    ReservationStatus.APPROVED,
                    "Already approved request",
                ),
                "pending_overlap_approved": add_reservation(
                    "active_a",
                    "student",
                    base + timedelta(hours=3, minutes=15),
                    base + timedelta(hours=4, minutes=15),
                    ReservationStatus.PENDING,
                    "Pending request overlapping approved",
                ),
                "laboran_pending_a": add_reservation(
                    "active_a",
                    "laboran",
                    base + timedelta(hours=6),
                    base + timedelta(hours=7),
                    ReservationStatus.PENDING,
                    "Laboran own pending request",
                ),
                "student_approved_a": add_reservation(
                    "active_a",
                    "student",
                    base + timedelta(hours=8),
                    base + timedelta(hours=9),
                    ReservationStatus.APPROVED,
                    "Student approved request",
                ),
                "archive_target_pending": add_reservation(
                    "archive_target",
                    "student",
                    base + timedelta(hours=10),
                    base + timedelta(hours=11),
                    ReservationStatus.PENDING,
                    "Archive target pending request",
                ),
            }
            approved_a = reservations["approved_a"]
            approved_a.reviewed_by_id = users["laboran"].id
            approved_a.reviewed_at = base + timedelta(hours=2)
            student_approved_a = reservations["student_approved_a"]
            student_approved_a.reviewed_by_id = users["laboran"].id
            student_approved_a.reviewed_at = base + timedelta(hours=7)

            session.commit()
            self.user_ids = {key: user.id for key, user in users.items()}
            self.laboratory_ids = {
                key: laboratory.id for key, laboratory in laboratories.items()
            }
            self.equipment_ids = {
                key: item.id for key, item in equipment.items()
            }
            self.reservation_ids = {
                key: reservation.id for key, reservation in reservations.items()
            }

    def fetch(self, method: str, path: str, form: dict | None = None):
        return asyncio.run(self.client.request(method, path, form))

    def set_identity(self, user_id: int) -> None:
        self.fetch("POST", "/_test/identity", {"user_id": str(user_id)})

    def login(self, user_key: str) -> None:
        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids[user_key])

    def get_as(self, user_key: str, path: str):
        self.login(user_key)
        return self.fetch("GET", path)

    def csrf_token(self, user_key: str, path: str) -> str:
        status, _, body = self.get_as(user_key, path)
        self.assertEqual(status, 200, body[:500])
        match = CSRF_INPUT_PATTERN.search(body)
        self.assertIsNotNone(match, f"No CSRF token found at {path}")
        return match.group(1).decode("ascii")

    def post_form(self, path: str, form: dict):
        return self.fetch("POST", path, form)

    def reservation_snapshot(self, reservation_id: int) -> dict | None:
        with self.app.state.session_factory() as session:
            reservation = session.get(Reservation, reservation_id)
            if reservation is None:
                return None
            return {
                "status": reservation.status,
                "reviewed_by_id": reservation.reviewed_by_id,
                "reviewed_at": reservation.reviewed_at,
                "rejection_reason": reservation.rejection_reason,
                "start_time": reservation.start_time,
                "end_time": reservation.end_time,
                "purpose": reservation.purpose,
                "user_id": reservation.user_id,
            }

    def reservation_count(self) -> int:
        with self.app.state.session_factory() as session:
            return len(list(session.scalars(select(Reservation))))

    def future_window(self, *, minutes: int = 60) -> tuple[str, str, datetime, datetime]:
        start = (
            datetime.now(timezone.utc) + timedelta(days=7)
        ).replace(second=0, microsecond=0)
        end = start + timedelta(minutes=minutes)
        return (
            format_wib_input(start),
            format_wib_input(end),
            start,
            end,
        )

    def assert_status(self, reservation_key: str, expected: ReservationStatus) -> None:
        snapshot = self.reservation_snapshot(self.reservation_ids[reservation_key])
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["status"], expected.value)

    def test_requires_authentication(self) -> None:
        for method, path in (
            ("GET", "/reservations"),
            ("GET", "/reservations/new"),
            ("GET", f"/reservations/{self.reservation_ids['student_pending_a']}"),
            ("POST", "/reservations"),
        ):
            with self.subTest(method=method, path=path):
                status, _, _ = self.fetch(method, path)
                self.assertEqual(status, 401)

    def test_navigation_and_equipment_reserve_cta(self) -> None:
        status, _, body = self.fetch("GET", "/login")
        self.assertEqual(status, 200)
        self.assertNotIn(b'data-testid="nav-reservations-link"', body)

        status, _, body = self.get_as("student", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="nav-reservations-link"', body)
        self.assertIn(b'href="/reservations"', body)

        active_id = self.equipment_ids["active_a"]
        status, _, body = self.get_as("student", f"/equipment/{active_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Reserve this equipment", body)
        self.assertIn(
            f'href="/reservations/new?equipment_id={active_id}"'.encode("ascii"),
            body,
        )

        for equipment_key in ("restricted_a", "maintenance_a"):
            with self.subTest(equipment=equipment_key):
                status, _, body = self.get_as(
                    "student",
                    f"/equipment/{self.equipment_ids[equipment_key]}",
                )
                self.assertEqual(status, 200)
                self.assertNotIn(b"Reserve this equipment", body)
                self.assertNotIn(
                    f'equipment_id={self.equipment_ids[equipment_key]}'.encode("ascii"),
                    body,
                )

        archived_id = self.equipment_ids["archived_a"]
        status, _, body = self.get_as("laboran", f"/equipment/{archived_id}")
        self.assertEqual(status, 200)
        self.assertNotIn(b"Reserve this equipment", body)

        status, _, _ = self.get_as("student", f"/equipment/{archived_id}")
        self.assertEqual(status, 404)

    def test_student_list_shows_only_own_reservations(self) -> None:
        status, _, body = self.get_as("student", "/reservations")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 5)
        for key in (
            "student_pending_a",
            "student_pending_b",
            "pending_overlap_approved",
            "student_approved_a",
            "archive_target_pending",
        ):
            self.assertIn(
                f'/reservations/{self.reservation_ids[key]}"'.encode("ascii"),
                body,
            )
        for key in ("researcher_pending_a", "laboran_pending_a"):
            self.assertNotIn(
                f'/reservations/{self.reservation_ids[key]}"'.encode("ascii"),
                body,
            )

    def test_admin_list_shows_all_without_review_controls(self) -> None:
        status, _, body = self.get_as("admin", "/reservations")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 8)
        for key in self.reservation_ids:
            self.assertIn(
                f'/reservations/{self.reservation_ids[key]}"'.encode("ascii"),
                body,
            )
        for reservation_id in self.reservation_ids.values():
            self.assertNotIn(
                f"/reservations/{reservation_id}/approve".encode("ascii"),
                body,
            )
            self.assertNotIn(
                f"/reservations/{reservation_id}/reject".encode("ascii"),
                body,
            )

        detail_id = self.reservation_ids["student_pending_a"]
        status, _, body = self.get_as("admin", f"/reservations/{detail_id}")
        self.assertEqual(status, 200)
        self.assertNotIn(f"/reservations/{detail_id}/approve".encode("ascii"), body)
        self.assertNotIn(f"/reservations/{detail_id}/reject".encode("ascii"), body)

        token = self.csrf_token("admin", "/reservations/new")
        status, _, _ = self.post_form(
            f"/reservations/{detail_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 403)
        self.assert_status("student_pending_a", ReservationStatus.PENDING)

    def test_laboran_scope_and_unassigned_visibility(self) -> None:
        status, _, body = self.get_as("laboran", "/reservations")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 7)
        self.assertIn(
            f'/reservations/{self.reservation_ids["student_pending_a"]}"'.encode(
                "ascii"
            ),
            body,
        )
        self.assertNotIn(
            f'/reservations/{self.reservation_ids["student_pending_b"]}"'.encode(
                "ascii"
            ),
            body,
        )

        status, _, _ = self.get_as(
            "laboran",
            f"/reservations/{self.reservation_ids['student_pending_b']}",
        )
        self.assertEqual(status, 404)

        status, _, body = self.get_as("unassigned_laboran", "/reservations")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 0)
        self.assertIn(b"No reservations yet", body)

        status, _, _ = self.get_as(
            "unassigned_laboran",
            f"/reservations/{self.reservation_ids['student_pending_a']}",
        )
        self.assertEqual(status, 404)

    def test_student_cannot_view_another_users_reservation(self) -> None:
        status, _, _ = self.get_as(
            "student",
            f"/reservations/{self.reservation_ids['researcher_pending_a']}",
        )
        self.assertEqual(status, 404)

        status, _, body = self.get_as(
            "student",
            f"/reservations/{self.reservation_ids['student_pending_b']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Student lab B request", body)

    def test_create_form_lists_only_eligible_equipment(self) -> None:
        status, _, body = self.get_as("student", "/reservations/new")
        self.assertEqual(status, 200)
        for key in ("active_a", "active_b", "archive_target"):
            self.assertIn(
                f'<option value="{self.equipment_ids[key]}"'.encode("ascii"),
                body,
            )
        for key in ("restricted_a", "maintenance_a", "archived_a"):
            self.assertNotIn(
                f'<option value="{self.equipment_ids[key]}"'.encode("ascii"),
                body,
            )
        self.assertIn(b'name="csrf_token"', body)
        self.assertIn(b'type="datetime-local"', body)

        active_id = self.equipment_ids["active_a"]
        status, _, body = self.get_as(
            "student",
            f"/reservations/new?equipment_id={active_id}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b'data-testid="selected-equipment-summary"', body)
        self.assertIn(b"Active Analyzer A", body)

        status, _, body = self.get_as(
            "student",
            f"/reservations/new?equipment_id={self.equipment_ids['restricted_a']}",
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b'data-testid="selected-equipment-summary"', body)

    def test_create_reservation_persists_utc_and_redirects(self) -> None:
        token = self.csrf_token("student", "/reservations/new")
        start_wib, end_wib, start_utc, end_utc = self.future_window()
        before = self.reservation_count()

        status, headers, _ = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["active_b"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "  Route creation purpose  ",
            },
        )
        self.assertEqual(status, 303)
        location = headers[b"location"].decode("ascii")
        self.assertTrue(location.startswith("/reservations/"))
        reservation_id = int(location.rsplit("/", 1)[1])
        self.assertEqual(self.reservation_count(), before + 1)

        snapshot = self.reservation_snapshot(reservation_id)
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot["start_time"], parse_wib_datetime(start_wib))
        self.assertEqual(snapshot["end_time"], parse_wib_datetime(end_wib))
        self.assertEqual(snapshot["start_time"], start_utc)
        self.assertEqual(snapshot["end_time"], end_utc)
        self.assertEqual(snapshot["purpose"], "Route creation purpose")
        self.assertEqual(snapshot["status"], ReservationStatus.PENDING.value)
        self.assertEqual(snapshot["user_id"], self.user_ids["student"])

        status, _, body = self.fetch("GET", location)
        self.assertEqual(status, 200)
        self.assertIn(b"submitted for review", body)
        self.assertIn(b"Route creation purpose", body)
        self.assertIn(f"{format_wib(start_utc)} WIB".encode("ascii"), body)

    def test_create_validation_rerenders_form(self) -> None:
        token = self.csrf_token("student", "/reservations/new")
        start_wib, end_wib, _, _ = self.future_window()
        before = self.reservation_count()

        short_start, short_end, _, _ = self.future_window(minutes=29)
        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["active_a"]),
                "start_time": short_start,
                "end_time": short_end,
                "purpose": "Too short",
            },
        )
        self.assertEqual(status, 422)
        self.assertIn(b"at least 30 minutes", body)
        self.assertIn(short_start.encode("ascii"), body)
        self.assertIn(b"Too short", body)

        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["active_a"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "   ",
            },
        )
        self.assertEqual(status, 422)
        self.assertIn(b"purpose is required", body)

        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["active_a"]),
                "start_time": "not-a-date",
                "end_time": end_wib,
                "purpose": "Invalid start",
            },
        )
        self.assertEqual(status, 422)
        self.assertIn(b"start_time must be a valid WIB datetime", body)

        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": "abc",
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "Invalid equipment",
            },
        )
        self.assertEqual(status, 422)
        self.assertIn(b"equipment_id must be a positive integer", body)

        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["restricted_a"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "Restricted equipment",
            },
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Equipment is not available for reservation", body)

        self.assertEqual(self.reservation_count(), before)

    def test_create_archived_equipment_conflict_for_admin(self) -> None:
        token = self.csrf_token("admin", "/reservations/new")
        start_wib, end_wib, _, _ = self.future_window()
        before = self.reservation_count()
        status, _, body = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["archived_a"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "Archived equipment",
            },
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Archived equipment cannot be reserved", body)
        self.assertEqual(self.reservation_count(), before)

    def test_laboran_cannot_create_outside_assigned_laboratory(self) -> None:
        token = self.csrf_token("laboran", "/reservations/new")
        start_wib, end_wib, _, _ = self.future_window()
        before = self.reservation_count()
        status, _, _ = self.post_form(
            "/reservations",
            {
                "csrf_token": token,
                "equipment_id": str(self.equipment_ids["active_b"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "Out of scope",
            },
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.reservation_count(), before)

    def test_create_requires_csrf(self) -> None:
        self.login("student")
        start_wib, end_wib, _, _ = self.future_window()
        before = self.reservation_count()
        status, _, _ = self.post_form(
            "/reservations",
            {
                "equipment_id": str(self.equipment_ids["active_a"]),
                "start_time": start_wib,
                "end_time": end_wib,
                "purpose": "No CSRF",
            },
        )
        self.assertEqual(status, 403)
        self.assertEqual(self.reservation_count(), before)

    def test_approve_success_auto_rejects_overlaps(self) -> None:
        target_id = self.reservation_ids["student_pending_a"]
        token = self.csrf_token("laboran", f"/reservations/{target_id}")
        status, headers, _ = self.post_form(
            f"/reservations/{target_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            headers[b"location"].decode("ascii"),
            f"/reservations/{target_id}",
        )

        status, _, body = self.fetch("GET", f"/reservations/{target_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Approved", body)
        self.assertIn(b"automatically rejected", body)

        approved = self.reservation_snapshot(target_id)
        overlapping = self.reservation_snapshot(
            self.reservation_ids["researcher_pending_a"]
        )
        self.assertEqual(approved["status"], ReservationStatus.APPROVED.value)
        self.assertEqual(approved["reviewed_by_id"], self.user_ids["laboran"])
        self.assertIsNotNone(approved["reviewed_at"])
        self.assertEqual(overlapping["status"], ReservationStatus.REJECTED.value)
        self.assertEqual(overlapping["reviewed_by_id"], self.user_ids["laboran"])
        self.assertEqual(overlapping["reviewed_at"], approved["reviewed_at"])
        self.assertIn("Automatically rejected", overlapping["rejection_reason"])
        self.assert_status("student_pending_b", ReservationStatus.PENDING)

    def test_self_approval_forbidden_and_review_controls_hidden(self) -> None:
        target_id = self.reservation_ids["laboran_pending_a"]
        status, _, body = self.get_as("laboran", f"/reservations/{target_id}")
        self.assertEqual(status, 200)
        self.assertNotIn(
            f"/reservations/{target_id}/approve".encode("ascii"),
            body,
        )
        self.assertIn(
            f"/reservations/{target_id}/reject".encode("ascii"),
            body,
        )
        self.assertIn(
            f"/reservations/{target_id}/cancel".encode("ascii"),
            body,
        )
        match = CSRF_INPUT_PATTERN.search(body)
        self.assertIsNotNone(match)
        token = match.group(1).decode("ascii")

        status, _, _ = self.post_form(
            f"/reservations/{target_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 403)
        self.assert_status("laboran_pending_a", ReservationStatus.PENDING)

    def test_reject_success_and_validation(self) -> None:
        target_id = self.reservation_ids["researcher_pending_a"]
        token = self.csrf_token("laboran", f"/reservations/{target_id}")
        status, headers, _ = self.post_form(
            f"/reservations/{target_id}/reject",
            {"csrf_token": token, "rejection_reason": "  Schedule conflict  "},
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            headers[b"location"].decode("ascii"),
            f"/reservations/{target_id}",
        )

        status, _, body = self.fetch("GET", f"/reservations/{target_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Rejected", body)
        self.assertIn(b"Schedule conflict", body)

        snapshot = self.reservation_snapshot(target_id)
        self.assertEqual(snapshot["status"], ReservationStatus.REJECTED.value)
        self.assertEqual(snapshot["reviewed_by_id"], self.user_ids["laboran"])
        self.assertIsNotNone(snapshot["reviewed_at"])
        self.assertEqual(snapshot["rejection_reason"], "Schedule conflict")

        pending_id = self.reservation_ids["student_pending_a"]
        token = self.csrf_token("laboran", f"/reservations/{pending_id}")
        status, _, body = self.post_form(
            f"/reservations/{pending_id}/reject",
            {"csrf_token": token},
        )
        self.assertEqual(status, 422)
        self.assertIn(b"rejection_reason is required", body)
        self.assert_status("student_pending_a", ReservationStatus.PENDING)

        status, _, body = self.post_form(
            f"/reservations/{pending_id}/reject",
            {
                "csrf_token": token,
                "rejection_reason": "r" * 501,
            },
        )
        self.assertEqual(status, 422)
        self.assertIn(b"at most 500 characters", body)
        self.assert_status("student_pending_a", ReservationStatus.PENDING)

    def test_laboran_can_reject_own_reservation(self) -> None:
        target_id = self.reservation_ids["laboran_pending_a"]
        token = self.csrf_token("laboran", f"/reservations/{target_id}")
        status, _, _ = self.post_form(
            f"/reservations/{target_id}/reject",
            {"csrf_token": token, "rejection_reason": "Self rejection"},
        )
        self.assertEqual(status, 303)
        snapshot = self.reservation_snapshot(target_id)
        self.assertEqual(snapshot["status"], ReservationStatus.REJECTED.value)
        self.assertEqual(snapshot["rejection_reason"], "Self rejection")

    def test_reject_requires_csrf(self) -> None:
        target_id = self.reservation_ids["researcher_pending_a"]
        self.login("laboran")
        status, _, _ = self.post_form(
            f"/reservations/{target_id}/reject",
            {"rejection_reason": "No CSRF"},
        )
        self.assertEqual(status, 403)
        self.assert_status("researcher_pending_a", ReservationStatus.PENDING)

    def test_cancel_own_pending_and_scope_errors(self) -> None:
        target_id = self.reservation_ids["student_pending_a"]
        token = self.csrf_token("student", f"/reservations/{target_id}")
        status, headers, _ = self.post_form(
            f"/reservations/{target_id}/cancel",
            {"csrf_token": token},
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            headers[b"location"].decode("ascii"),
            f"/reservations/{target_id}",
        )

        status, _, body = self.fetch("GET", f"/reservations/{target_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Cancelled", body)
        snapshot = self.reservation_snapshot(target_id)
        self.assertEqual(snapshot["status"], ReservationStatus.CANCELLED.value)
        self.assertIsNone(snapshot["reviewed_by_id"])
        self.assertIsNone(snapshot["reviewed_at"])
        self.assertIsNone(snapshot["rejection_reason"])

        other_id = self.reservation_ids["researcher_pending_a"]
        token = self.csrf_token("student", "/reservations/new")
        status, _, _ = self.post_form(
            f"/reservations/{other_id}/cancel",
            {"csrf_token": token},
        )
        self.assertEqual(status, 404)
        self.assert_status("researcher_pending_a", ReservationStatus.PENDING)

        approved_id = self.reservation_ids["student_approved_a"]
        token = self.csrf_token("student", "/reservations/new")
        status, _, body = self.post_form(
            f"/reservations/{approved_id}/cancel",
            {"csrf_token": token},
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Only pending reservations can be cancelled", body)
        self.assert_status("student_approved_a", ReservationStatus.APPROVED)

        token = self.csrf_token("admin", "/reservations/new")
        status, _, _ = self.post_form(
            f"/reservations/{self.reservation_ids['student_pending_b']}/cancel",
            {"csrf_token": token},
        )
        self.assertEqual(status, 404)
        self.assert_status("student_pending_b", ReservationStatus.PENDING)

    def test_cancel_requires_csrf(self) -> None:
        target_id = self.reservation_ids["student_pending_a"]
        self.login("student")
        status, _, _ = self.post_form(f"/reservations/{target_id}/cancel", {})
        self.assertEqual(status, 403)
        self.assert_status("student_pending_a", ReservationStatus.PENDING)

    def test_approve_conflicts_and_archived_equipment_rerender(self) -> None:
        conflict_id = self.reservation_ids["pending_overlap_approved"]
        token = self.csrf_token("laboran", f"/reservations/{conflict_id}")
        status, _, body = self.post_form(
            f"/reservations/{conflict_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 409)
        self.assertIn(b"conflicts with an approved reservation", body)
        self.assert_status("pending_overlap_approved", ReservationStatus.PENDING)

        approved_id = self.reservation_ids["approved_a"]
        token = self.csrf_token("laboran", "/reservations/new")
        status, _, body = self.post_form(
            f"/reservations/{approved_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Only pending reservations can be approved", body)
        self.assert_status("approved_a", ReservationStatus.APPROVED)

        target_id = self.reservation_ids["archive_target_pending"]
        with self.app.state.session_factory() as session:
            equipment = session.get(
                Equipment,
                self.equipment_ids["archive_target"],
            )
            equipment.archived_at = datetime.now(timezone.utc)
            equipment.archived_by_id = self.user_ids["admin"]
            session.commit()

        token = self.csrf_token("laboran", f"/reservations/{target_id}")
        status, _, body = self.post_form(
            f"/reservations/{target_id}/approve",
            {"csrf_token": token},
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Archived equipment cannot be reserved", body)
        self.assert_status("archive_target_pending", ReservationStatus.PENDING)

    def test_approve_requires_csrf(self) -> None:
        target_id = self.reservation_ids["student_pending_a"]
        self.login("laboran")
        status, _, _ = self.post_form(f"/reservations/{target_id}/approve", {})
        self.assertEqual(status, 403)
        self.assert_status("student_pending_a", ReservationStatus.PENDING)

    def test_list_filters(self) -> None:
        status, _, body = self.get_as("admin", "/reservations?status=PENDING")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 6)
        self.assertIn(
            f'/reservations/{self.reservation_ids["student_pending_a"]}"'.encode(
                "ascii"
            ),
            body,
        )
        self.assertNotIn(
            f'/reservations/{self.reservation_ids["approved_a"]}"'.encode("ascii"),
            body,
        )

        status, _, body = self.get_as(
            "admin",
            f"/reservations?equipment_id={self.equipment_ids['active_b']}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 1)
        self.assertIn(
            f'/reservations/{self.reservation_ids["student_pending_b"]}"'.encode(
                "ascii"
            ),
            body,
        )

        status, _, body = self.get_as("admin", "/reservations?status=APPROVED")
        self.assertEqual(status, 200)
        self.assertEqual(body.count(b'data-testid="reservation-row"'), 2)

        status, _, _ = self.get_as("admin", "/reservations?status=BOGUS")
        self.assertEqual(status, 422)

    def test_wib_display_in_list_and_detail(self) -> None:
        target_id = self.reservation_ids["student_pending_a"]
        start_text = f"{format_wib(self.base)} WIB".encode("ascii")
        end_text = f"{format_wib(self.base + timedelta(hours=1))} WIB".encode(
            "ascii"
        )

        status, _, body = self.get_as("student", "/reservations")
        self.assertEqual(status, 200)
        self.assertIn(format_wib(self.base).encode("ascii"), body)

        status, _, body = self.get_as(
            "student",
            f"/reservations/{target_id}",
        )
        self.assertEqual(status, 200)
        self.assertIn(start_text, body)
        self.assertIn(end_text, body)


if __name__ == "__main__":
    unittest.main()
