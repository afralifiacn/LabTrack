import asyncio
import re
import unittest
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.factory import create_app
from app.models import (
    Equipment,
    EquipmentCondition,
    InventoryAudit,
    Laboratory,
    OperationalStatus,
    Reservation,
    ReservationStatus,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.inventory import (
    archive_equipment as real_archive_equipment,
    create_equipment as real_create_equipment,
    update_equipment as real_update_equipment,
)


TEST_SECRET_KEY = "LabTrack-test-equipment-management-key-2026-11-11"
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


class EquipmentManagementTests(unittest.TestCase):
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
        self.create_test_records()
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

    def create_test_records(self) -> None:
        with self.app.state.session_factory() as session:
            self.laboratories = {
                key: Laboratory(
                    name=f"Laboratory {key.upper()}",
                    code=f"LAB-{key.upper()}",
                    room_location=f"Room {key.upper()}",
                )
                for key in ("a", "b")
            }
            session.add_all(self.laboratories.values())
            session.flush()

            roles = {
                "admin": UserRole.ADMIN,
                "laboran": UserRole.LAB_ASSISTANT,
                "unassigned_laboran": UserRole.LAB_ASSISTANT,
                "student": UserRole.STUDENT,
                "researcher": UserRole.RESEARCHER,
            }
            self.users = {
                key: User(
                    name=key,
                    email=f"{key}@example.test",
                    password_hash="not-used-by-management-tests",
                    role=role,
                )
                for key, role in roles.items()
            }
            session.add_all(self.users.values())
            session.flush()
            session.add(
                UserLaboratory(
                    user_id=self.users["laboran"].id,
                    laboratory_id=self.laboratories["a"].id,
                )
            )

            equipment_specs = {
                "active_a": ("EQ-A-001", "Active Analyzer A", "a", None),
                "active_b": ("EQ-B-001", "Active Analyzer B", "b", None),
                "edit_target": ("EQ-A-EDIT", "Original Name", "a", None),
                "archive_ok": ("EQ-A-ARCHIVE", "Archive Candidate", "a", None),
                "archive_blocked": ("EQ-A-BLOCK", "Blocked Candidate", "a", None),
                "archived_a": ("EQ-A-ARCH", "Archived Analyzer", "a", "archived"),
            }
            self.equipment = {}
            for key, (asset_code, name, laboratory_key, state) in equipment_specs.items():
                self.equipment[key] = Equipment(
                    laboratory_id=self.laboratories[laboratory_key].id,
                    asset_code=asset_code,
                    name=name,
                    brand_model=f"Model {asset_code}",
                    storage_location=f"Bench {laboratory_key.upper()}",
                    condition=EquipmentCondition.GOOD.value,
                    operational_status=OperationalStatus.AVAILABLE.value,
                )
                if state == "archived":
                    self.equipment[key].archived_at = datetime(
                        2026, 10, 5, 9, 30, tzinfo=timezone.utc
                    )
                    self.equipment[key].archived_by_id = self.users["admin"].id
            session.add_all(self.equipment.values())
            session.flush()

            now = datetime.now(timezone.utc)
            session.add(
                Reservation(
                    equipment_id=self.equipment["archive_blocked"].id,
                    user_id=self.users["student"].id,
                    start_time=now + timedelta(days=1),
                    end_time=now + timedelta(days=1, hours=1),
                    purpose="Archive blocker",
                    status=ReservationStatus.PENDING.value,
                )
            )
            session.commit()

            self.user_ids = {key: user.id for key, user in self.users.items()}
            self.laboratory_ids = {
                key: laboratory.id for key, laboratory in self.laboratories.items()
            }
            self.equipment_ids = {
                key: equipment.id for key, equipment in self.equipment.items()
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
        self.assertEqual(status, 200)
        match = CSRF_INPUT_PATTERN.search(body)
        self.assertIsNotNone(match, f"No CSRF token found at {path}")
        return match.group(1).decode("ascii")

    def post_form(self, path: str, form: dict):
        return self.fetch("POST", path, form)

    def equipment_snapshot(self, equipment_id: int) -> dict | None:
        with self.app.state.session_factory() as session:
            equipment = session.get(Equipment, equipment_id)
            if equipment is None:
                return None
            return {
                "id": equipment.id,
                "laboratory_id": equipment.laboratory_id,
                "asset_code": equipment.asset_code,
                "asset_code_key": equipment.asset_code_key,
                "name": equipment.name,
                "brand_model": equipment.brand_model,
                "storage_location": equipment.storage_location,
                "condition": equipment.condition,
                "operational_status": equipment.operational_status,
                "is_manually_restricted": equipment.is_manually_restricted,
                "archived_at": equipment.archived_at,
                "archived_by_id": equipment.archived_by_id,
            }

    def equipment_by_code(self, asset_code_key: str) -> dict | None:
        with self.app.state.session_factory() as session:
            equipment = session.scalar(
                select(Equipment).where(
                    Equipment.asset_code_key == asset_code_key
                )
            )
            if equipment is None:
                return None
            return {
                "id": equipment.id,
                "laboratory_id": equipment.laboratory_id,
                "asset_code": equipment.asset_code,
                "name": equipment.name,
                "brand_model": equipment.brand_model,
                "storage_location": equipment.storage_location,
                "condition": equipment.condition,
                "operational_status": equipment.operational_status,
                "is_manually_restricted": equipment.is_manually_restricted,
                "archived_at": equipment.archived_at,
            }

    def equipment_count(self) -> int:
        with self.app.state.session_factory() as session:
            return session.scalar(
                select(func.count()).select_from(Equipment)
            )

    def audit_rows(self, equipment_id: int) -> list[dict]:
        with self.app.state.session_factory() as session:
            rows = session.scalars(
                select(InventoryAudit)
                .where(InventoryAudit.equipment_id == equipment_id)
                .order_by(InventoryAudit.id)
            ).all()
            return [
                {
                    "action": row.action,
                    "actor_id": row.actor_id,
                    "before_values": row.before_values,
                    "after_values": row.after_values,
                }
                for row in rows
            ]

    def audit_count(self) -> int:
        with self.app.state.session_factory() as session:
            return session.scalar(
                select(func.count()).select_from(InventoryAudit)
            )

    def create_form(self, **overrides) -> dict:
        form = {
            "laboratory_id": str(self.laboratory_ids["a"]),
            "asset_code": "EQ-NEW-1",
            "name": "New Analyzer",
            "brand_model": "",
            "storage_location": "Bench New",
            "condition": EquipmentCondition.GOOD.value,
            "operational_status": OperationalStatus.AVAILABLE.value,
        }
        form.update(overrides)
        return form

    def edit_form(self, **overrides) -> dict:
        form = {
            "asset_code": "EQ-A-EDIT",
            "name": "Updated Name",
            "brand_model": "",
            "storage_location": "Updated Bench",
            "condition": EquipmentCondition.FAIR.value,
            "operational_status": OperationalStatus.UNDER_MAINTENANCE.value,
        }
        form.update(overrides)
        return form

    def test_management_routes_require_management_permission(self) -> None:
        for user_key in ("admin", "laboran"):
            with self.subTest(user=user_key):
                status, _, _ = self.get_as(user_key, "/equipment/new")
                self.assertEqual(status, 200)

        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                status, _, _ = self.get_as(user_key, "/equipment/new")
                self.assertEqual(status, 403)
                status, _, _ = self.get_as(
                    user_key,
                    f"/equipment/{self.equipment_ids['active_a']}/edit",
                )
                self.assertEqual(status, 403)

        self.login("student")
        status, _, _ = self.post_form(
            f"/equipment/{self.equipment_ids['active_a']}/archive",
            {"csrf_token": "not-a-token", "confirm_archive": "yes"},
        )
        self.assertEqual(status, 403)

        self.client = ASGIClient(self.app)
        status, _, _ = self.fetch("GET", "/equipment/new")
        self.assertEqual(status, 401)
        status, _, _ = self.fetch(
            "GET", f"/equipment/{self.equipment_ids['active_a']}/edit"
        )
        self.assertEqual(status, 401)

    def test_create_form_laboratory_options_are_scoped(self) -> None:
        status, _, admin_body = self.get_as("admin", "/equipment/new")
        self.assertEqual(status, 200)
        self.assertIn(b"Laboratory A", admin_body)
        self.assertIn(b"Laboratory B", admin_body)

        status, _, laboran_body = self.get_as("laboran", "/equipment/new")
        self.assertEqual(status, 200)
        self.assertIn(b"Laboratory A", laboran_body)
        self.assertNotIn(b"Laboratory B", laboran_body)

        status, _, unassigned_body = self.get_as(
            "unassigned_laboran", "/equipment/new"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Laboratory A", unassigned_body)
        self.assertNotIn(b"Laboratory B", unassigned_body)
        self.assertIn(b"Select a laboratory", unassigned_body)

    def test_create_equipment_success_creates_record_and_audit(self) -> None:
        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form(
            asset_code=" eq-new-1 ",
            name=" New Analyzer ",
            brand_model="",
            storage_location=" Bench New ",
        )
        form["csrf_token"] = token
        status, headers, _ = self.post_form("/equipment", form)
        self.assertEqual(status, 303)
        location = headers[b"location"].decode("ascii")
        self.assertTrue(location.startswith("/equipment/"))

        created = self.equipment_by_code("EQ-NEW-1")
        self.assertIsNotNone(created)
        self.assertEqual(created["name"], "New Analyzer")
        self.assertIsNone(created["brand_model"])
        self.assertEqual(created["storage_location"], "Bench New")
        self.assertEqual(created["laboratory_id"], self.laboratory_ids["a"])
        self.assertFalse(created["is_manually_restricted"])
        self.assertIsNone(created["archived_at"])

        audits = self.audit_rows(created["id"])
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "CREATE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, detail_body = self.fetch("GET", location)
        self.assertEqual(status, 200)
        self.assertIn(b"was created.", detail_body)

    def test_create_duplicate_asset_code_rerenders_with_values_and_409(self) -> None:
        before_count = self.equipment_count()
        before_audits = self.audit_count()
        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form(
            asset_code="EQ-A-001",
            name="Duplicate Analyzer",
            brand_model="",
        )
        form["csrf_token"] = token
        status, _, body = self.post_form("/equipment", form)
        self.assertEqual(status, 409)
        self.assertIn(b"Asset code already exists.", body)
        self.assertIn(b"Duplicate Analyzer", body)
        self.assertIn(b"EQ-A-001", body)
        self.assertEqual(self.equipment_count(), before_count)
        self.assertEqual(self.audit_count(), before_audits)

    def test_create_validation_rerenders_with_values_and_422(self) -> None:
        before_count = self.equipment_count()
        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form(
            asset_code="EQ-NEW-BLANK",
            name="",
            storage_location="Bench Blank",
        )
        form["csrf_token"] = token
        status, _, body = self.post_form("/equipment", form)
        self.assertEqual(status, 422)
        self.assertIn(b"name is required.", body)
        self.assertIn(b"EQ-NEW-BLANK", body)
        self.assertIn(b"Bench Blank", body)
        self.assertIn(
            f'value="{self.laboratory_ids["a"]}" selected'.encode(), body
        )
        self.assertEqual(self.equipment_count(), before_count)

    def test_create_rejects_out_of_scope_and_missing_laboratory(self) -> None:
        before_count = self.equipment_count()

        token = self.csrf_token("laboran", "/equipment/new")
        form = self.create_form(laboratory_id=str(self.laboratory_ids["b"]))
        form["csrf_token"] = token
        status, _, _ = self.post_form("/equipment", form)
        self.assertEqual(status, 404)

        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form(laboratory_id="999999")
        form["csrf_token"] = token
        status, _, _ = self.post_form("/equipment", form)
        self.assertEqual(status, 404)

        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form(laboratory_id="not-a-number")
        form["csrf_token"] = token
        status, _, body = self.post_form("/equipment", form)
        self.assertEqual(status, 422)
        self.assertIn(b"laboratory_id must be a positive integer.", body)
        self.assertIn(b"EQ-NEW-1", body)

        self.assertEqual(self.equipment_count(), before_count)

    def test_create_ignores_non_editable_fields(self) -> None:
        token = self.csrf_token("admin", "/equipment/new")
        form = self.create_form()
        form.update(
            {
                "csrf_token": token,
                "is_manually_restricted": "true",
                "archived_at": "2026-01-01T00:00:00Z",
                "archived_by_id": str(self.user_ids["admin"]),
            }
        )
        status, _, _ = self.post_form("/equipment", form)
        self.assertEqual(status, 303)

        created = self.equipment_by_code("EQ-NEW-1")
        self.assertIsNotNone(created)
        self.assertFalse(created["is_manually_restricted"])
        self.assertIsNone(created["archived_at"])

    def test_edit_form_and_successful_update(self) -> None:
        equipment_id = self.equipment_ids["edit_target"]
        original = self.equipment_snapshot(equipment_id)

        status, _, body = self.get_as(
            "admin", f"/equipment/{equipment_id}/edit"
        )
        self.assertEqual(status, 200)
        self.assertIn(f'action="/equipment/{equipment_id}/edit"'.encode(), body)
        self.assertIn(b"EQ-A-EDIT", body)
        self.assertIn(b"Original Name", body)
        self.assertNotIn(b'name="laboratory_id"', body)
        self.assertNotIn(b'name="is_manually_restricted"', body)
        self.assertNotIn(b'name="archived_at"', body)
        self.assertNotIn(b'name="archived_by_id"', body)

        token = self.csrf_token("admin", f"/equipment/{equipment_id}/edit")
        form = self.edit_form(
            asset_code=" eq-a-edit-2 ",
            name="Updated Name",
            brand_model="",
            storage_location=" Updated Bench ",
        )
        form["csrf_token"] = token
        status, headers, _ = self.post_form(
            f"/equipment/{equipment_id}/edit", form
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            headers[b"location"].decode("ascii"),
            f"/equipment/{equipment_id}",
        )

        updated = self.equipment_snapshot(equipment_id)
        self.assertEqual(updated["asset_code"], "EQ-A-EDIT-2")
        self.assertEqual(updated["name"], "Updated Name")
        self.assertIsNone(updated["brand_model"])
        self.assertEqual(updated["storage_location"], "Updated Bench")
        self.assertEqual(
            updated["condition"], EquipmentCondition.FAIR.value
        )
        self.assertEqual(
            updated["operational_status"],
            OperationalStatus.UNDER_MAINTENANCE.value,
        )
        self.assertEqual(updated["laboratory_id"], original["laboratory_id"])
        self.assertIs(
            updated["is_manually_restricted"],
            original["is_manually_restricted"],
        )
        self.assertIsNone(updated["archived_at"])

        audits = self.audit_rows(equipment_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "UPDATE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNotNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, detail_body = self.fetch(
            "GET", f"/equipment/{equipment_id}"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"was updated.", detail_body)

    def test_edit_preserves_values_on_conflict_and_validation(self) -> None:
        equipment_id = self.equipment_ids["edit_target"]
        before = self.equipment_snapshot(equipment_id)
        before_audits = self.audit_count()

        token = self.csrf_token("admin", f"/equipment/{equipment_id}/edit")
        form = self.edit_form(asset_code="EQ-B-001", name="Conflict Name")
        form["csrf_token"] = token
        status, _, body = self.post_form(
            f"/equipment/{equipment_id}/edit", form
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Asset code already exists.", body)
        self.assertIn(b"Conflict Name", body)
        self.assertIn(b"EQ-B-001", body)
        self.assertEqual(self.equipment_snapshot(equipment_id), before)

        token = self.csrf_token("admin", f"/equipment/{equipment_id}/edit")
        form = self.edit_form(name="", asset_code="EQ-A-EDIT")
        form["csrf_token"] = token
        status, _, body = self.post_form(
            f"/equipment/{equipment_id}/edit", form
        )
        self.assertEqual(status, 422)
        self.assertIn(b"name is required.", body)
        self.assertIn(b"EQ-A-EDIT", body)
        self.assertEqual(self.equipment_snapshot(equipment_id), before)
        self.assertEqual(self.audit_count(), before_audits)

    def test_edit_scope_and_missing_records(self) -> None:
        equipment_id = self.equipment_ids["active_a"]

        status, _, _ = self.get_as(
            "laboran", f"/equipment/{equipment_id}/edit"
        )
        self.assertEqual(status, 200)

        status, _, _ = self.get_as(
            "laboran", f"/equipment/{self.equipment_ids['active_b']}/edit"
        )
        self.assertEqual(status, 404)

        status, _, _ = self.get_as("admin", "/equipment/999999/edit")
        self.assertEqual(status, 404)

        token = self.csrf_token("laboran", f"/equipment/{equipment_id}/edit")
        form = self.edit_form(asset_code="EQ-A-001", name="Scoped Update")
        form["csrf_token"] = token
        status, _, _ = self.post_form(
            f"/equipment/{self.equipment_ids['active_b']}/edit", form
        )
        self.assertEqual(status, 404)

    def test_edit_rejects_archived_records(self) -> None:
        equipment_id = self.equipment_ids["archived_a"]
        before = self.equipment_snapshot(equipment_id)
        before_audits = self.audit_count()

        status, _, _ = self.get_as("admin", f"/equipment/{equipment_id}/edit")
        self.assertEqual(status, 409)

        token = self.csrf_token(
            "admin", f"/equipment/{self.equipment_ids['active_a']}"
        )
        form = self.edit_form(asset_code="EQ-A-ARCH", name="Should Not Apply")
        form["csrf_token"] = token
        status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/edit", form
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.equipment_snapshot(equipment_id), before)
        self.assertEqual(self.audit_count(), before_audits)

    def test_archive_success_and_audit(self) -> None:
        equipment_id = self.equipment_ids["archive_ok"]
        token = self.csrf_token("admin", f"/equipment/{equipment_id}")
        status, headers, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"].decode("ascii"), "/equipment")

        archived = self.equipment_snapshot(equipment_id)
        self.assertIsNotNone(archived["archived_at"])
        self.assertEqual(archived["archived_by_id"], self.user_ids["admin"])

        audits = self.audit_rows(equipment_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "ARCHIVE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNotNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, catalog_body = self.fetch("GET", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b"was archived.", catalog_body)

        repeat_status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(repeat_status, 409)
        self.assertEqual(self.equipment_snapshot(equipment_id), archived)
        self.assertEqual(len(self.audit_rows(equipment_id)), 1)

    def test_archive_requires_csrf_and_explicit_confirmation(self) -> None:
        equipment_id = self.equipment_ids["archive_ok"]

        self.login("admin")
        status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": "invalid-token", "confirm_archive": "yes"},
        )
        self.assertEqual(status, 403)

        token = self.csrf_token("admin", f"/equipment/{equipment_id}")
        status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token},
        )
        self.assertEqual(status, 422)

        status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token, "confirm_archive": "no"},
        )
        self.assertEqual(status, 422)

        self.assertIsNone(self.equipment_snapshot(equipment_id)["archived_at"])
        self.assertEqual(self.audit_count(), 0)

    def test_archive_blocks_reservations_and_archived_records(self) -> None:
        blocked_id = self.equipment_ids["archive_blocked"]
        token = self.csrf_token("admin", f"/equipment/{blocked_id}")
        status, _, _ = self.post_form(
            f"/equipment/{blocked_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 409)
        self.assertIsNone(self.equipment_snapshot(blocked_id)["archived_at"])

        archived_id = self.equipment_ids["archived_a"]
        token = self.csrf_token("admin", "/equipment/new")
        status, _, _ = self.post_form(
            f"/equipment/{archived_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.audit_count(), 0)

    def test_archive_blocks_approved_future_reservations(self) -> None:
        now = datetime.now(timezone.utc)
        with self.app.state.session_factory() as session:
            equipment = Equipment(
                laboratory_id=self.laboratory_ids["a"],
                asset_code="EQ-A-APPROVED",
                name="Approved Reservation Target",
                brand_model="Model EQ-A-APPROVED",
                storage_location="Bench A",
                condition=EquipmentCondition.GOOD.value,
                operational_status=OperationalStatus.AVAILABLE.value,
            )
            session.add(equipment)
            session.flush()
            session.add(
                Reservation(
                    equipment_id=equipment.id,
                    user_id=self.user_ids["student"],
                    start_time=now + timedelta(hours=1),
                    end_time=now + timedelta(hours=2),
                    purpose="Approved archive blocker",
                    status=ReservationStatus.APPROVED.value,
                )
            )
            session.commit()
            equipment_id = equipment.id

        before_audits = self.audit_count()
        token = self.csrf_token("admin", f"/equipment/{equipment_id}")
        status, _, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 409)
        self.assertIsNone(self.equipment_snapshot(equipment_id)["archived_at"])
        self.assertEqual(self.audit_count(), before_audits)

    def test_archive_by_laboran_within_assigned_scope_succeeds(self) -> None:
        equipment_id = self.equipment_ids["active_a"]
        token = self.csrf_token("laboran", f"/equipment/{equipment_id}")
        status, headers, _ = self.post_form(
            f"/equipment/{equipment_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"].decode("ascii"), "/equipment")

        archived = self.equipment_snapshot(equipment_id)
        self.assertIsNotNone(archived["archived_at"])
        self.assertEqual(archived["archived_by_id"], self.user_ids["laboran"])

        audits = self.audit_rows(equipment_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "ARCHIVE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["laboran"])

    def test_archive_scope_and_permissions(self) -> None:
        status, _, _ = self.get_as(
            "laboran", f"/equipment/{self.equipment_ids['active_a']}"
        )
        self.assertEqual(status, 200)
        token = self.csrf_token(
            "laboran", f"/equipment/{self.equipment_ids['active_a']}"
        )
        status, _, _ = self.post_form(
            f"/equipment/{self.equipment_ids['active_b']}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 404)

        token = self.csrf_token(
            "admin", f"/equipment/{self.equipment_ids['active_a']}"
        )
        status, _, _ = self.post_form(
            "/equipment/999999/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 404)

    def test_catalog_and_detail_management_controls_visibility(self) -> None:
        active_id = self.equipment_ids["active_a"]
        archived_id = self.equipment_ids["archived_a"]

        status, _, admin_catalog = self.get_as("admin", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b"Add equipment", admin_catalog)
        self.assertIn(b'href="/equipment/new"', admin_catalog)
        self.assertIn(f'href="/equipment/{active_id}/edit"'.encode(), admin_catalog)
        self.assertIn(
            f'action="/equipment/{active_id}/archive"'.encode(), admin_catalog
        )
        self.assertNotIn(
            f'href="/equipment/{archived_id}/edit"'.encode(), admin_catalog
        )
        self.assertNotIn(
            f'action="/equipment/{archived_id}/archive"'.encode(), admin_catalog
        )

        status, _, laboran_catalog = self.get_as("laboran", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b"Add equipment", laboran_catalog)
        self.assertIn(
            f'href="/equipment/{active_id}/edit"'.encode(), laboran_catalog
        )
        self.assertNotIn(
            f'href="/equipment/{self.equipment_ids["active_b"]}/edit"'.encode(),
            laboran_catalog,
        )

        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                status, _, catalog_body = self.get_as(user_key, "/equipment")
                self.assertEqual(status, 200)
                self.assertNotIn(b"Add equipment", catalog_body)
                self.assertNotIn(b"/edit", catalog_body)
                self.assertNotIn(b"/archive", catalog_body)
                self.assertNotIn(b'name="csrf_token"', catalog_body)

        status, _, admin_detail = self.get_as("admin", f"/equipment/{active_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Edit equipment", admin_detail)
        self.assertIn(b"Archive equipment", admin_detail)
        self.assertIn(b'name="csrf_token"', admin_detail)

        status, _, student_detail = self.get_as(
            "student", f"/equipment/{active_id}"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Edit equipment", student_detail)
        self.assertNotIn(b"Archive equipment", student_detail)
        self.assertNotIn(b'name="csrf_token"', student_detail)

        status, _, archived_detail = self.get_as(
            "admin", f"/equipment/{archived_id}"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Edit equipment", archived_detail)
        self.assertNotIn(b"Archive equipment", archived_detail)

    def test_services_are_called_exactly_once(self) -> None:
        with patch(
            "app.routers.equipment.create_equipment",
            wraps=real_create_equipment,
        ) as mocked_create:
            token = self.csrf_token("admin", "/equipment/new")
            form = self.create_form(asset_code="EQ-ONCE-CREATE")
            form["csrf_token"] = token
            status, _, _ = self.post_form("/equipment", form)
            self.assertEqual(status, 303)
            self.assertEqual(mocked_create.call_count, 1)

        equipment_id = self.equipment_ids["edit_target"]
        with patch(
            "app.routers.equipment.update_equipment",
            wraps=real_update_equipment,
        ) as mocked_update:
            token = self.csrf_token("admin", f"/equipment/{equipment_id}/edit")
            form = self.edit_form(asset_code="EQ-A-EDIT", name="Once Update")
            form["csrf_token"] = token
            status, _, _ = self.post_form(
                f"/equipment/{equipment_id}/edit", form
            )
            self.assertEqual(status, 303)
            self.assertEqual(mocked_update.call_count, 1)

        archive_id = self.equipment_ids["archive_ok"]
        with patch(
            "app.routers.equipment.archive_equipment",
            wraps=real_archive_equipment,
        ) as mocked_archive:
            token = self.csrf_token("admin", f"/equipment/{archive_id}")
            status, _, _ = self.post_form(
                f"/equipment/{archive_id}/archive",
                {"csrf_token": token, "confirm_archive": "yes"},
            )
            self.assertEqual(status, 303)
            self.assertEqual(mocked_archive.call_count, 1)


if __name__ == "__main__":
    unittest.main()
