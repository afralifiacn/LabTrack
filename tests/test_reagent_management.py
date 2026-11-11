import asyncio
import re
import unittest
from datetime import date, datetime, timedelta, timezone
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
    InventoryAudit,
    Laboratory,
    Reagent,
    ReagentUnit,
    User,
    UserLaboratory,
    UserRole,
)
from app.services.inventory import (
    archive_reagent as real_archive_reagent,
    create_reagent as real_create_reagent,
    update_reagent as real_update_reagent,
)


TEST_SECRET_KEY = "LabTrack-test-reagent-management-key-2026-11-11"
CSRF_INPUT_PATTERN = re.compile(rb'name="csrf_token" value="([^"]+)"')


def reagent_snapshot(reagent: Reagent) -> dict:
    return {
        "id": reagent.id,
        "laboratory_id": reagent.laboratory_id,
        "name": reagent.name,
        "name_key": reagent.name_key,
        "batch_number": reagent.batch_number,
        "batch_number_key": reagent.batch_number_key,
        "quantity": reagent.quantity,
        "unit": reagent.unit,
        "min_threshold": reagent.min_threshold,
        "storage_location": reagent.storage_location,
        "expiration_date": reagent.expiration_date,
        "archived_at": reagent.archived_at,
        "archived_by_id": reagent.archived_by_id,
    }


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


class ReagentManagementTests(unittest.TestCase):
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
        self.today = date.today()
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

            reagent_specs = {
                "active_a": (
                    "Active Buffer",
                    "LOT-A-001",
                    "a",
                    2.0,
                    1.0,
                    ReagentUnit.ML,
                    60,
                ),
                "active_b": (
                    "Active Standard",
                    "LOT-B-001",
                    "b",
                    4.0,
                    2.0,
                    ReagentUnit.L,
                    90,
                ),
                "edit_target": (
                    "Original Reagent",
                    "LOT-A-EDIT",
                    "a",
                    5.5,
                    2.0,
                    ReagentUnit.G,
                    120,
                ),
                "duplicate_source": (
                    "Buffer Alpha",
                    "LOT-DUP",
                    "a",
                    1.0,
                    0.0,
                    ReagentUnit.ML,
                    45,
                ),
                "archive_ok": (
                    "Archive Candidate",
                    "LOT-A-ARCHIVE",
                    "a",
                    3.0,
                    1.0,
                    ReagentUnit.ML,
                    30,
                ),
            }
            self.reagents = {}
            for key, (
                name,
                batch_number,
                laboratory_key,
                quantity,
                min_threshold,
                unit,
                expiry_offset,
            ) in reagent_specs.items():
                self.reagents[key] = Reagent(
                    laboratory_id=self.laboratories[laboratory_key].id,
                    name=name,
                    batch_number=batch_number,
                    quantity=quantity,
                    unit=unit.value,
                    min_threshold=min_threshold,
                    storage_location=f"Cabinet {laboratory_key.upper()}",
                    expiration_date=self.today + timedelta(days=expiry_offset),
                )
            session.add_all(self.reagents.values())

            archived_at = datetime(2026, 10, 6, 8, 15, tzinfo=timezone.utc)
            self.archived_reagents = {
                "archived_a": Reagent(
                    laboratory_id=self.laboratories["a"].id,
                    name="Archived Buffer",
                    batch_number="LOT-A-OLD",
                    quantity=1.0,
                    unit=ReagentUnit.ML.value,
                    min_threshold=5.0,
                    storage_location="Archive Cabinet A",
                    expiration_date=self.today - timedelta(days=2),
                    archived_at=archived_at,
                    archived_by_id=self.users["admin"].id,
                ),
                "archived_b": Reagent(
                    laboratory_id=self.laboratories["b"].id,
                    name="Archived Standard",
                    batch_number="LOT-B-OLD",
                    quantity=20.0,
                    unit=ReagentUnit.G.value,
                    min_threshold=5.0,
                    storage_location="Archive Cabinet B",
                    expiration_date=self.today + timedelta(days=60),
                    archived_at=archived_at,
                    archived_by_id=self.users["admin"].id,
                ),
            }
            session.add_all(self.archived_reagents.values())
            session.commit()

            self.user_ids = {key: user.id for key, user in self.users.items()}
            self.laboratory_ids = {
                key: laboratory.id for key, laboratory in self.laboratories.items()
            }
            self.reagent_ids = {
                key: reagent.id for key, reagent in self.reagents.items()
            }
            self.archived_reagent_ids = {
                key: reagent.id
                for key, reagent in self.archived_reagents.items()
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

    def reagent_snapshot(self, reagent_id: int) -> dict | None:
        with self.app.state.session_factory() as session:
            reagent = session.get(Reagent, reagent_id)
            if reagent is None:
                return None
            return reagent_snapshot(reagent)

    def reagent_by_batch_key(self, batch_key: str) -> dict | None:
        with self.app.state.session_factory() as session:
            reagent = session.scalar(
                select(Reagent).where(Reagent.batch_number_key == batch_key)
            )
            if reagent is None:
                return None
            return reagent_snapshot(reagent)

    def reagent_count(self) -> int:
        with self.app.state.session_factory() as session:
            return session.scalar(select(func.count()).select_from(Reagent))

    def audit_rows(self, reagent_id: int) -> list[dict]:
        with self.app.state.session_factory() as session:
            rows = session.scalars(
                select(InventoryAudit)
                .where(InventoryAudit.reagent_id == reagent_id)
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
            "name": "New Reagent",
            "batch_number": "LOT-NEW-1",
            "quantity": "2.5",
            "unit": ReagentUnit.ML.value,
            "min_threshold": "1.0",
            "storage_location": "Cabinet New",
            "expiration_date": "2027-06-30",
        }
        form.update(overrides)
        return form

    def edit_form(self, **overrides) -> dict:
        form = {
            "name": "Updated Reagent",
            "batch_number": "LOT-A-EDIT",
            "quantity": "7.5",
            "unit": ReagentUnit.L.value,
            "min_threshold": "3.0",
            "storage_location": "Updated Cabinet",
            "expiration_date": "2027-12-31",
        }
        form.update(overrides)
        return form

    def test_management_routes_require_management_permission(self) -> None:
        for user_key in ("admin", "laboran"):
            with self.subTest(user=user_key):
                status, _, _ = self.get_as(user_key, "/reagents/new")
                self.assertEqual(status, 200)

        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                status, _, _ = self.get_as(user_key, "/reagents/new")
                self.assertEqual(status, 403)
                status, _, _ = self.get_as(
                    user_key,
                    f"/reagents/{self.reagent_ids['active_a']}/edit",
                )
                self.assertEqual(status, 403)

        self.login("student")
        status, _, _ = self.post_form(
            f"/reagents/{self.reagent_ids['active_a']}/archive",
            {"csrf_token": "not-a-token", "confirm_archive": "yes"},
        )
        self.assertEqual(status, 403)

        self.client = ASGIClient(self.app)
        status, _, _ = self.fetch("GET", "/reagents/new")
        self.assertEqual(status, 401)
        status, _, _ = self.fetch(
            "GET", f"/reagents/{self.reagent_ids['active_a']}/edit"
        )
        self.assertEqual(status, 401)

    def test_create_form_laboratory_options_are_scoped(self) -> None:
        status, _, admin_body = self.get_as("admin", "/reagents/new")
        self.assertEqual(status, 200)
        self.assertIn(b"Laboratory A", admin_body)
        self.assertIn(b"Laboratory B", admin_body)

        status, _, laboran_body = self.get_as("laboran", "/reagents/new")
        self.assertEqual(status, 200)
        self.assertIn(b"Laboratory A", laboran_body)
        self.assertNotIn(b"Laboratory B", laboran_body)

        status, _, unassigned_body = self.get_as(
            "unassigned_laboran", "/reagents/new"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Laboratory A", unassigned_body)
        self.assertNotIn(b"Laboratory B", unassigned_body)
        self.assertIn(b"Select a laboratory", unassigned_body)

    def test_create_reagent_success_creates_record_and_audit(self) -> None:
        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form(
            name=" New Reagent ",
            batch_number=" lot-new-1 ",
            quantity="2.5",
            min_threshold="1.0",
            storage_location=" Cabinet New ",
            expiration_date="2027-06-30",
        )
        form["csrf_token"] = token
        status, headers, _ = self.post_form("/reagents", form)
        self.assertEqual(status, 303)
        location = headers[b"location"].decode("ascii")
        self.assertTrue(location.startswith("/reagents/"))

        created = self.reagent_by_batch_key("lot-new-1")
        self.assertIsNotNone(created)
        self.assertEqual(created["name"], "New Reagent")
        self.assertEqual(created["name_key"], "new reagent")
        self.assertEqual(created["batch_number"], "lot-new-1")
        self.assertEqual(created["batch_number_key"], "lot-new-1")
        self.assertEqual(created["quantity"], 2.5)
        self.assertEqual(created["unit"], ReagentUnit.ML.value)
        self.assertEqual(created["min_threshold"], 1.0)
        self.assertEqual(created["storage_location"], "Cabinet New")
        self.assertEqual(created["expiration_date"], date(2027, 6, 30))
        self.assertEqual(created["laboratory_id"], self.laboratory_ids["a"])
        self.assertIsNone(created["archived_at"])
        self.assertIsNone(created["archived_by_id"])

        audits = self.audit_rows(created["id"])
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "CREATE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, detail_body = self.fetch("GET", location)
        self.assertEqual(status, 200)
        self.assertIn(b"was created.", detail_body)

    def test_create_normalized_duplicate_rerenders_with_values_and_409(self) -> None:
        before_count = self.reagent_count()
        before_audits = self.audit_count()
        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form(
            name=" buffer alpha ",
            batch_number="lot-dup",
            storage_location="Duplicate Cabinet",
        )
        form["csrf_token"] = token
        status, _, body = self.post_form("/reagents", form)
        self.assertEqual(status, 409)
        self.assertIn(b"Reagent batch already exists.", body)
        self.assertIn(b'value=" buffer alpha "', body)
        self.assertIn(b'value="lot-dup"', body)
        self.assertIn(b"Duplicate Cabinet", body)
        self.assertIn(
            f'value="{self.laboratory_ids["a"]}" selected'.encode(), body
        )
        self.assertEqual(self.reagent_count(), before_count)
        self.assertEqual(self.audit_count(), before_audits)

    def test_create_allows_same_normalized_batch_in_different_laboratory(self) -> None:
        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form(
            laboratory_id=str(self.laboratory_ids["b"]),
            name=" buffer alpha ",
            batch_number="lot-dup",
            storage_location="Cabinet B Duplicate",
        )
        form["csrf_token"] = token
        status, headers, _ = self.post_form("/reagents", form)
        self.assertEqual(status, 303)
        self.assertTrue(headers[b"location"].decode("ascii").startswith("/reagents/"))

        with self.app.state.session_factory() as session:
            created = session.scalar(
                select(Reagent).where(
                    Reagent.laboratory_id == self.laboratory_ids["b"],
                    Reagent.name_key == "buffer alpha",
                    Reagent.batch_number_key == "lot-dup",
                )
            )
            self.assertIsNotNone(created)
            self.assertEqual(created.laboratory_id, self.laboratory_ids["b"])

    def test_create_validation_rerenders_with_values_and_422(self) -> None:
        before_count = self.reagent_count()
        before_audits = self.audit_count()
        token = self.csrf_token("admin", "/reagents/new")
        cases = (
            ("name", "", "name is required."),
            ("batch_number", "   ", "batch_number is required."),
            ("storage_location", "", "storage_location is required."),
            ("expiration_date", "", "expiration_date must be a valid date."),
            ("expiration_date", "not-a-date", "expiration_date must be a valid date."),
            ("quantity", "", "quantity must be a number."),
            ("quantity", "not-a-number", "quantity must be a number."),
            ("quantity", "-1", "quantity must be finite and nonnegative."),
            ("quantity", "nan", "quantity must be finite and nonnegative."),
            ("quantity", "inf", "quantity must be finite and nonnegative."),
            ("quantity", "1e400", "quantity must be finite and nonnegative."),
            ("min_threshold", "-1", "min_threshold must be finite and nonnegative."),
            ("min_threshold", "nan", "min_threshold must be finite and nonnegative."),
            ("unit", "ton", "Invalid unit."),
        )
        for field, value, expected_detail in cases:
            with self.subTest(field=field, value=value):
                form = self.create_form(
                    name="Validation Reagent",
                    batch_number="LOT-VALIDATE",
                )
                form[field] = value
                form["csrf_token"] = token
                status, _, body = self.post_form("/reagents", form)
                self.assertEqual(status, 422)
                self.assertIn(expected_detail.encode(), body)
                if field == "batch_number":
                    self.assertIn(b'value="   "', body)
                else:
                    self.assertIn(b"LOT-VALIDATE", body)
                self.assertIn(b'action="/reagents"', body)

        self.assertEqual(self.reagent_count(), before_count)
        self.assertEqual(self.audit_count(), before_audits)

    def test_create_rejects_out_of_scope_and_invalid_laboratory(self) -> None:
        before_count = self.reagent_count()

        token = self.csrf_token("laboran", "/reagents/new")
        form = self.create_form(laboratory_id=str(self.laboratory_ids["b"]))
        form["csrf_token"] = token
        status, _, _ = self.post_form("/reagents", form)
        self.assertEqual(status, 404)

        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form(laboratory_id="999999")
        form["csrf_token"] = token
        status, _, _ = self.post_form("/reagents", form)
        self.assertEqual(status, 404)

        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form(laboratory_id="not-a-number")
        form["csrf_token"] = token
        status, _, body = self.post_form("/reagents", form)
        self.assertEqual(status, 422)
        self.assertIn(b"laboratory_id must be a positive integer.", body)
        self.assertIn(b"LOT-NEW-1", body)

        self.assertEqual(self.reagent_count(), before_count)

    def test_create_ignores_non_editable_and_archive_metadata(self) -> None:
        token = self.csrf_token("admin", "/reagents/new")
        form = self.create_form()
        form.update(
            {
                "csrf_token": token,
                "name_key": "forged-name-key",
                "batch_number_key": "forged-batch-key",
                "archived_at": "2026-01-01T00:00:00Z",
                "archived_by_id": str(self.user_ids["admin"]),
            }
        )
        status, _, _ = self.post_form("/reagents", form)
        self.assertEqual(status, 303)

        created = self.reagent_by_batch_key("lot-new-1")
        self.assertIsNotNone(created)
        self.assertEqual(created["name_key"], "new reagent")
        self.assertEqual(created["batch_number_key"], "lot-new-1")
        self.assertIsNone(created["archived_at"])
        self.assertIsNone(created["archived_by_id"])

    def test_edit_form_and_successful_update(self) -> None:
        reagent_id = self.reagent_ids["edit_target"]
        original = self.reagent_snapshot(reagent_id)

        status, _, body = self.get_as("admin", f"/reagents/{reagent_id}/edit")
        self.assertEqual(status, 200)
        self.assertIn(f'action="/reagents/{reagent_id}/edit"'.encode(), body)
        self.assertIn(b"Original Reagent", body)
        self.assertIn(b"LOT-A-EDIT", body)
        self.assertIn(b'value="5.5"', body)
        self.assertIn(b'value="g" selected', body)
        self.assertIn(b"Laboratory A", body)
        self.assertNotIn(b'name="laboratory_id"', body)
        self.assertNotIn(b'name="archived_at"', body)
        self.assertNotIn(b'name="archived_by_id"', body)

        token = self.csrf_token("admin", f"/reagents/{reagent_id}/edit")
        form = self.edit_form(
            name=" Updated Reagent ",
            batch_number=" lot-a-edit ",
            quantity="7.5",
            unit=ReagentUnit.L.value,
            min_threshold="3.0",
            storage_location=" Updated Cabinet ",
            expiration_date="2027-12-31",
        )
        form["csrf_token"] = token
        status, headers, _ = self.post_form(
            f"/reagents/{reagent_id}/edit", form
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            headers[b"location"].decode("ascii"),
            f"/reagents/{reagent_id}",
        )

        updated = self.reagent_snapshot(reagent_id)
        self.assertEqual(updated["name"], "Updated Reagent")
        self.assertEqual(updated["batch_number"], "lot-a-edit")
        self.assertEqual(updated["quantity"], 7.5)
        self.assertEqual(updated["unit"], ReagentUnit.L.value)
        self.assertEqual(updated["min_threshold"], 3.0)
        self.assertEqual(updated["storage_location"], "Updated Cabinet")
        self.assertEqual(updated["expiration_date"], date(2027, 12, 31))
        self.assertEqual(updated["laboratory_id"], original["laboratory_id"])
        self.assertIsNone(updated["archived_at"])
        self.assertIsNone(updated["archived_by_id"])

        audits = self.audit_rows(reagent_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "UPDATE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNotNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, detail_body = self.fetch("GET", f"/reagents/{reagent_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"was updated.", detail_body)

    def test_edit_preserves_values_on_conflict_and_validation(self) -> None:
        reagent_id = self.reagent_ids["edit_target"]
        before = self.reagent_snapshot(reagent_id)
        before_audits = self.audit_count()

        token = self.csrf_token("admin", f"/reagents/{reagent_id}/edit")
        form = self.edit_form(name=" buffer alpha ", batch_number="lot-dup")
        form["csrf_token"] = token
        status, _, body = self.post_form(
            f"/reagents/{reagent_id}/edit", form
        )
        self.assertEqual(status, 409)
        self.assertIn(b"Reagent batch already exists.", body)
        self.assertIn(b'value=" buffer alpha "', body)
        self.assertIn(b'value="lot-dup"', body)
        self.assertIn(b"Laboratory A", body)
        self.assertNotIn(b'name="laboratory_id"', body)
        self.assertEqual(self.reagent_snapshot(reagent_id), before)

        token = self.csrf_token("admin", f"/reagents/{reagent_id}/edit")
        form = self.edit_form(name="", batch_number="LOT-A-EDIT")
        form["csrf_token"] = token
        status, _, body = self.post_form(
            f"/reagents/{reagent_id}/edit", form
        )
        self.assertEqual(status, 422)
        self.assertIn(b"name is required.", body)
        self.assertIn(b"LOT-A-EDIT", body)
        self.assertEqual(self.reagent_snapshot(reagent_id), before)

        token = self.csrf_token("admin", f"/reagents/{reagent_id}/edit")
        form = self.edit_form(quantity="nan", batch_number="LOT-A-EDIT")
        form["csrf_token"] = token
        status, _, body = self.post_form(
            f"/reagents/{reagent_id}/edit", form
        )
        self.assertEqual(status, 422)
        self.assertIn(b"quantity must be finite and nonnegative.", body)
        self.assertIn(b'value="nan"', body)
        self.assertEqual(self.reagent_snapshot(reagent_id), before)
        self.assertEqual(self.audit_count(), before_audits)

    def test_edit_scope_and_missing_records(self) -> None:
        reagent_id = self.reagent_ids["active_a"]

        status, _, _ = self.get_as(
            "laboran", f"/reagents/{reagent_id}/edit"
        )
        self.assertEqual(status, 200)

        status, _, _ = self.get_as(
            "laboran", f"/reagents/{self.reagent_ids['active_b']}/edit"
        )
        self.assertEqual(status, 404)

        status, _, _ = self.get_as("admin", "/reagents/999999/edit")
        self.assertEqual(status, 404)

        token = self.csrf_token("laboran", f"/reagents/{reagent_id}/edit")
        form = self.edit_form(batch_number="LOT-A-EDIT")
        form["csrf_token"] = token
        status, _, _ = self.post_form(
            f"/reagents/{self.reagent_ids['active_b']}/edit", form
        )
        self.assertEqual(status, 404)

    def test_edit_rejects_archived_records(self) -> None:
        reagent_id = self.archived_reagent_ids["archived_a"]
        before = self.reagent_snapshot(reagent_id)
        before_audits = self.audit_count()

        status, _, _ = self.get_as("admin", f"/reagents/{reagent_id}/edit")
        self.assertEqual(status, 409)

        token = self.csrf_token(
            "admin", f"/reagents/{self.reagent_ids['active_a']}"
        )
        form = self.edit_form(batch_number="LOT-A-EDIT", name="Should Not Apply")
        form["csrf_token"] = token
        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/edit", form
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.reagent_snapshot(reagent_id), before)
        self.assertEqual(self.audit_count(), before_audits)

    def test_archive_success_and_audit(self) -> None:
        reagent_id = self.reagent_ids["archive_ok"]
        token = self.csrf_token("admin", f"/reagents/{reagent_id}")
        status, headers, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"].decode("ascii"), "/reagents")

        archived = self.reagent_snapshot(reagent_id)
        self.assertIsNotNone(archived["archived_at"])
        self.assertEqual(archived["archived_by_id"], self.user_ids["admin"])

        audits = self.audit_rows(reagent_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0]["action"], "ARCHIVE")
        self.assertEqual(audits[0]["actor_id"], self.user_ids["admin"])
        self.assertIsNotNone(audits[0]["before_values"])
        self.assertIsNotNone(audits[0]["after_values"])

        status, _, catalog_body = self.fetch("GET", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"was archived.", catalog_body)

        repeat_status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(repeat_status, 409)
        self.assertEqual(self.reagent_snapshot(reagent_id), archived)
        self.assertEqual(len(self.audit_rows(reagent_id)), 1)

    def test_archive_requires_csrf_and_explicit_confirmation(self) -> None:
        reagent_id = self.reagent_ids["archive_ok"]

        self.login("admin")
        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": "invalid-token", "confirm_archive": "yes"},
        )
        self.assertEqual(status, 403)

        token = self.csrf_token("admin", f"/reagents/{reagent_id}")
        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token},
        )
        self.assertEqual(status, 422)

        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token, "confirm_archive": "no"},
        )
        self.assertEqual(status, 422)

        self.assertIsNone(self.reagent_snapshot(reagent_id)["archived_at"])
        self.assertEqual(self.audit_count(), 0)

    def test_archive_rejects_already_archived_records(self) -> None:
        reagent_id = self.archived_reagent_ids["archived_a"]
        before = self.reagent_snapshot(reagent_id)
        before_audits = self.audit_count()

        token = self.csrf_token(
            "admin", f"/reagents/{self.reagent_ids['active_a']}"
        )
        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.reagent_snapshot(reagent_id), before)
        self.assertEqual(self.audit_count(), before_audits)

    def test_archive_scope_and_missing_records(self) -> None:
        reagent_id = self.reagent_ids["archive_ok"]
        token = self.csrf_token("laboran", f"/reagents/{reagent_id}")
        status, _, _ = self.post_form(
            f"/reagents/{self.reagent_ids['active_b']}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 404)

        status, _, _ = self.post_form(
            f"/reagents/{reagent_id}/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 303)
        archived = self.reagent_snapshot(reagent_id)
        self.assertIsNotNone(archived["archived_at"])
        self.assertEqual(archived["archived_by_id"], self.user_ids["laboran"])

        token = self.csrf_token(
            "admin", f"/reagents/{self.reagent_ids['active_a']}"
        )
        status, _, _ = self.post_form(
            "/reagents/999999/archive",
            {"csrf_token": token, "confirm_archive": "yes"},
        )
        self.assertEqual(status, 404)

    def test_catalog_and_detail_management_controls_visibility(self) -> None:
        active_id = self.reagent_ids["active_a"]
        archived_id = self.archived_reagent_ids["archived_a"]

        status, _, admin_catalog = self.get_as("admin", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"Add reagent", admin_catalog)
        self.assertIn(b'href="/reagents/new"', admin_catalog)
        self.assertIn(f'href="/reagents/{active_id}/edit"'.encode(), admin_catalog)
        self.assertIn(
            f'action="/reagents/{active_id}/archive"'.encode(), admin_catalog
        )
        self.assertNotIn(
            f'href="/reagents/{archived_id}/edit"'.encode(), admin_catalog
        )
        self.assertNotIn(
            f'action="/reagents/{archived_id}/archive"'.encode(), admin_catalog
        )

        status, _, laboran_catalog = self.get_as("laboran", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"Add reagent", laboran_catalog)
        self.assertIn(
            f'href="/reagents/{active_id}/edit"'.encode(), laboran_catalog
        )
        self.assertNotIn(
            f'href="/reagents/{self.reagent_ids["active_b"]}/edit"'.encode(),
            laboran_catalog,
        )

        status, _, laboran_archived_catalog = self.get_as(
            "laboran", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-OLD", laboran_archived_catalog)
        self.assertNotIn(
            f'href="/reagents/{archived_id}/edit"'.encode(),
            laboran_archived_catalog,
        )
        self.assertNotIn(
            f'action="/reagents/{archived_id}/archive"'.encode(),
            laboran_archived_catalog,
        )

        for user_key in ("student", "researcher"):
            for query in ("", "?archive_status=all"):
                with self.subTest(user=user_key, query=query):
                    status, _, catalog_body = self.get_as(
                        user_key, f"/reagents{query}"
                    )
                    self.assertEqual(status, 200)
                    self.assertNotIn(b"Add reagent", catalog_body)
                    self.assertNotIn(b"/edit", catalog_body)
                    self.assertNotIn(b"/archive", catalog_body)
                    self.assertNotIn(b'name="csrf_token"', catalog_body)

        status, _, admin_detail = self.get_as("admin", f"/reagents/{active_id}")
        self.assertEqual(status, 200)
        self.assertIn(b"Edit reagent", admin_detail)
        self.assertIn(b"Archive reagent", admin_detail)
        self.assertIn(b'name="csrf_token"', admin_detail)

        status, _, student_detail = self.get_as(
            "student", f"/reagents/{active_id}"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Edit reagent", student_detail)
        self.assertNotIn(b"Archive reagent", student_detail)
        self.assertNotIn(b'name="csrf_token"', student_detail)

        status, _, archived_detail = self.get_as(
            "admin", f"/reagents/{archived_id}"
        )
        self.assertEqual(status, 200)
        self.assertNotIn(b"Edit reagent", archived_detail)
        self.assertNotIn(b"Archive reagent", archived_detail)

    def test_archived_visibility_remains_manager_only(self) -> None:
        status, _, admin_body = self.get_as(
            "admin", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-OLD", admin_body)
        self.assertIn(b"LOT-B-OLD", admin_body)

        status, _, laboran_body = self.get_as(
            "laboran", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-OLD", laboran_body)
        self.assertNotIn(b"LOT-B-OLD", laboran_body)
        self.assertNotIn(b"Laboratory B", laboran_body)

        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.get_as(
                    user_key, "/reagents?archive_status=archived"
                )
                self.assertEqual(status, 200)
                self.assertNotIn(b"LOT-A-OLD", body)
                self.assertNotIn(b"LOT-B-OLD", body)
                self.assertNotIn(b'name="archive_status"', body)

    def test_services_are_called_exactly_once(self) -> None:
        with patch(
            "app.routers.reagents.create_reagent",
            wraps=real_create_reagent,
        ) as mocked_create:
            token = self.csrf_token("admin", "/reagents/new")
            form = self.create_form(batch_number="LOT-ONCE-CREATE")
            form["csrf_token"] = token
            status, _, _ = self.post_form("/reagents", form)
            self.assertEqual(status, 303)
            self.assertEqual(mocked_create.call_count, 1)

        reagent_id = self.reagent_ids["edit_target"]
        with patch(
            "app.routers.reagents.update_reagent",
            wraps=real_update_reagent,
        ) as mocked_update:
            token = self.csrf_token("admin", f"/reagents/{reagent_id}/edit")
            form = self.edit_form(name="Once Update", batch_number="LOT-A-EDIT")
            form["csrf_token"] = token
            status, _, _ = self.post_form(
                f"/reagents/{reagent_id}/edit", form
            )
            self.assertEqual(status, 303)
            self.assertEqual(mocked_update.call_count, 1)

        archive_id = self.reagent_ids["archive_ok"]
        with patch(
            "app.routers.reagents.archive_reagent",
            wraps=real_archive_reagent,
        ) as mocked_archive:
            token = self.csrf_token("admin", f"/reagents/{archive_id}")
            status, _, _ = self.post_form(
                f"/reagents/{archive_id}/archive",
                {"csrf_token": token, "confirm_archive": "yes"},
            )
            self.assertEqual(status, 303)
            self.assertEqual(mocked_archive.call_count, 1)


if __name__ == "__main__":
    unittest.main()
