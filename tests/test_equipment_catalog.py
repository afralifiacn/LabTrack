import asyncio
import unittest
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import PlainTextResponse

from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.factory import create_app
from app.models import (
    Equipment,
    EquipmentCondition,
    Laboratory,
    OperationalStatus,
    User,
    UserLaboratory,
    UserRole,
)


TEST_SECRET_KEY = "LabTrack-test-equipment-catalog-key-2026-11-10"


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


class EquipmentCatalogTests(unittest.TestCase):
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
        forged_role = form.get("role")
        if isinstance(forged_role, str):
            request.session["role"] = forged_role
        return PlainTextResponse("session set")

    def create_test_records(self) -> None:
        with self.app.state.session_factory() as session:
            self.laboratories = {
                key: Laboratory(
                    name=f"Laboratory {key.upper()}",
                    code=f"LAB-{key.upper()}",
                    room_location=f"Room {key.upper()}",
                )
                for key in ("a", "b", "c")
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
                    password_hash="not-used-by-catalog-tests",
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

            equipment_data = (
                (
                    "uvvis",
                    "UV-Vis Spectrophotometer",
                    "EQ-A-001",
                    "a",
                    EquipmentCondition.GOOD,
                    OperationalStatus.AVAILABLE,
                ),
                (
                    "hplc",
                    "HPLC System",
                    "EQ-B-001",
                    "b",
                    EquipmentCondition.DAMAGED,
                    OperationalStatus.NEEDS_INSPECTION,
                ),
                (
                    "centrifuge",
                    "Centrifuge",
                    "EQ-C-001",
                    "c",
                    EquipmentCondition.FAIR,
                    OperationalStatus.OUT_OF_SERVICE,
                ),
            )
            self.equipment = {
                key: Equipment(
                    laboratory_id=self.laboratories[laboratory_key].id,
                    asset_code=asset_code,
                    name=name,
                    brand_model=f"Model {asset_code}",
                    storage_location=f"Bench {laboratory_key.upper()}",
                    condition=condition.value,
                    operational_status=status.value,
                )
                for key, name, asset_code, laboratory_key, condition, status in equipment_data
            }
            session.add_all(self.equipment.values())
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

    def set_identity(self, user_id: int, *, role: str | None = None) -> None:
        form = {"user_id": str(user_id)}
        if role is not None:
            form["role"] = role
        self.fetch("POST", "/_test/identity", form)

    def request_as(self, user_key: str, path: str):
        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids[user_key])
        return self.fetch("GET", path)

    def test_catalog_requires_authentication(self) -> None:
        self.assertEqual(self.fetch("GET", "/equipment")[0], 401)
        self.assertEqual(self.fetch("GET", f"/equipment/{self.equipment_ids['uvvis']}")[0], 401)

    def test_all_roles_see_catalog_scope_required_by_policy(self) -> None:
        for user_key in ("admin", "student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.request_as(user_key, "/equipment")
                self.assertEqual(status, 200)
                for equipment in self.equipment.values():
                    self.assertIn(equipment.asset_code.encode(), body)

        status, _, body = self.request_as("laboran", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-A-001", body)
        self.assertNotIn(b"EQ-B-001", body)
        self.assertNotIn(b"EQ-C-001", body)
        self.assertNotIn(b"Laboratory B", body)
        self.assertNotIn(b"Laboratory C", body)

    def test_detail_routes_apply_role_scope_and_hide_out_of_scope_ids(self) -> None:
        for user_key in ("admin", "student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.request_as(
                    user_key,
                    f"/equipment/{self.equipment_ids['hplc']}",
                )
                self.assertEqual(status, 200)
                self.assertIn(b"EQ-B-001", body)

        status, _, own_body = self.request_as(
            "laboran",
            f"/equipment/{self.equipment_ids['uvvis']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-A-001", own_body)

        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids["laboran"])
        denied_status, _, denied_body = self.fetch(
            "GET", f"/equipment/{self.equipment_ids['hplc']}"
        )
        missing_status, _, missing_body = self.fetch("GET", "/equipment/999999")
        self.assertEqual(denied_status, 404)
        self.assertEqual(missing_status, 404)
        self.assertEqual(denied_body, missing_body)

    def test_search_matches_name_or_asset_code_case_insensitively(self) -> None:
        status, _, name_body = self.request_as("student", "/equipment?search=%20spectro%20")
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-A-001", name_body)
        self.assertNotIn(b"EQ-B-001", name_body)

        status, _, code_body = self.request_as("student", "/equipment?search=eq-c-001")
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-C-001", code_body)
        self.assertNotIn(b"EQ-A-001", code_body)

        status, _, literal_body = self.request_as("student", "/equipment?search=%25")
        self.assertEqual(status, 200)
        self.assertIn(b"No equipment matches these filters", literal_body)
        self.assertNotIn(b"EQ-A-001", literal_body)

    def test_laboratory_status_and_condition_filters_compose(self) -> None:
        query = urlencode(
            {
                "laboratory_id": self.laboratory_ids["b"],
                "operational_status": OperationalStatus.NEEDS_INSPECTION.value,
                "condition": EquipmentCondition.DAMAGED.value,
                "search": "hplc",
            }
        )
        status, _, body = self.request_as("researcher", f"/equipment?{query}")
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-B-001", body)
        self.assertNotIn(b"EQ-A-001", body)
        self.assertNotIn(b"EQ-C-001", body)
        self.assertIn(b"DAMAGED", body)

        status, _, status_body = self.request_as(
            "admin",
            f"/equipment?operational_status={OperationalStatus.OUT_OF_SERVICE.value}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-C-001", status_body)
        self.assertNotIn(b"EQ-A-001", status_body)

        status, _, condition_body = self.request_as(
            "admin",
            f"/equipment?condition={EquipmentCondition.FAIR.value}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-C-001", condition_body)
        self.assertNotIn(b"EQ-B-001", condition_body)

    def test_laboran_filters_never_expand_assignment_scope(self) -> None:
        query = urlencode(
            {
                "laboratory_id": self.laboratory_ids["b"],
                "role": UserRole.ADMIN.value,
                "user_id": self.user_ids["admin"],
                "laboratory_assignment": self.laboratory_ids["b"],
            }
        )
        status, _, body = self.request_as("laboran", f"/equipment?{query}")
        self.assertEqual(status, 200)
        self.assertIn(b"No equipment matches these filters", body)
        self.assertNotIn(b"EQ-B-001", body)

        status, _, body = self.request_as(
            "unassigned_laboran",
            f"/equipment?role=ADMIN&user_id={self.user_ids['admin']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"No equipment is available", body)
        self.assertNotIn(b"EQ-A-001", body)

    def test_current_database_assignment_changes_catalog_access(self) -> None:
        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids["laboran"])
        before = self.fetch("GET", "/equipment")[2]
        self.assertNotIn(b"EQ-B-001", before)

        with self.app.state.session_factory() as session:
            session.add(
                UserLaboratory(
                    user_id=self.user_ids["laboran"],
                    laboratory_id=self.laboratory_ids["b"],
                )
            )
            session.commit()

        after = self.fetch("GET", "/equipment")[2]
        self.assertIn(b"EQ-B-001", after)

    def test_invalid_filters_return_422_and_inaccessible_lab_returns_empty(self) -> None:
        for query in (
            "operational_status=UNKNOWN",
            "condition=UNKNOWN",
            "laboratory_id=not-a-number",
            "laboratory_id=0",
        ):
            with self.subTest(query=query):
                status, _, _ = self.request_as("student", f"/equipment?{query}")
                self.assertEqual(status, 422)

        status, _, body = self.request_as(
            "laboran",
            f"/equipment?laboratory_id={self.laboratory_ids['b']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"No equipment matches these filters", body)
        self.assertNotIn(b"Laboratory B", body)

    def test_filter_options_use_only_model_enum_values(self) -> None:
        status, _, body = self.request_as("admin", "/equipment")
        self.assertEqual(status, 200)
        for condition in EquipmentCondition:
            self.assertIn(f'value="{condition.value}"'.encode(), body)
        for condition in ("BROKEN", "UNKNOWN", "REPAIR_REQUIRED"):
            self.assertNotIn(f'value="{condition}"'.encode(), body)

    def test_detail_and_listing_render_equipment_fields(self) -> None:
        status, _, list_body = self.request_as("student", "/equipment")
        self.assertEqual(status, 200)
        for field in (b"EQ-A-001", b"UV-Vis Spectrophotometer", b"Laboratory A", b"Available", b"Good"):
            self.assertIn(field, list_body)

        status, _, detail_body = self.request_as(
            "student",
            f"/equipment/{self.equipment_ids['uvvis']}",
        )
        self.assertEqual(status, 200)
        for field in (b"EQ-A-001", b"UV-Vis Spectrophotometer", b"LAB-A", b"Bench A", b"Not restricted"):
            self.assertIn(field, detail_body)

    def test_forged_session_role_does_not_change_database_role(self) -> None:
        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids["laboran"], role=UserRole.ADMIN.value)
        status, _, body = self.fetch("GET", "/equipment")
        self.assertEqual(status, 200)
        self.assertIn(b"EQ-A-001", body)
        self.assertNotIn(b"EQ-B-001", body)


if __name__ == "__main__":
    unittest.main()
