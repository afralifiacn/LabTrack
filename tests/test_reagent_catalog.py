import asyncio
import unittest
from datetime import date, datetime, timedelta, timezone
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit

from fastapi import Request
from fastapi.responses import PlainTextResponse

from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.factory import create_app
from app.models import Laboratory, Reagent, ReagentUnit, User, UserLaboratory, UserRole


TEST_SECRET_KEY = "LabTrack-test-reagent-catalog-key-2026-11-10"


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


class ReagentCatalogTests(unittest.TestCase):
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
        self.today = date.today()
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

            reagent_data = (
                (
                    "alpha_today", "Alpha Buffer", "LOT-A-TODAY", "a",
                    10, 10, ReagentUnit.ML, 0,
                ),
                (
                    "alpha_30", "Alpha Buffer", "LOT-A-30", "a",
                    9, 10, ReagentUnit.L, 30,
                ),
                (
                    "alpha_lab_b", "Alpha Buffer", "LOT-B-01", "b",
                    3, 4, ReagentUnit.L, 30,
                ),
                (
                    "expired", "Beta Solution", "LOT-A-YESTERDAY", "a",
                    10, 9, ReagentUnit.G, -1,
                ),
                (
                    "valid", "Gamma Standard", "LOT-A-31", "a",
                    11, 10, ReagentUnit.G, 31,
                ),
                (
                    "wildcard", "100% _Control", "BATCH-100%_A", "a",
                    8, 8, ReagentUnit.BOTTLE, 31,
                ),
                (
                    "lab_c", "Cross-lab Sodium", "LOT-C-01", "c",
                    4, 2, ReagentUnit.KG, 31,
                ),
            )
            self.reagents = {
                key: Reagent(
                    laboratory_id=self.laboratories[laboratory_key].id,
                    name=name,
                    batch_number=batch_number,
                    quantity=quantity,
                    unit=unit.value,
                    min_threshold=min_threshold,
                    storage_location=f"Cabinet {laboratory_key.upper()}",
                    expiration_date=self.today + timedelta(days=expiry_offset),
                )
                for (
                    key,
                    name,
                    batch_number,
                    laboratory_key,
                    quantity,
                    min_threshold,
                    unit,
                    expiry_offset,
                ) in reagent_data
            }
            session.add_all(self.reagents.values())
            archived_at = datetime(2026, 10, 6, 8, 15, tzinfo=timezone.utc)
            self.archived_reagents = {
                "archived_a": Reagent(
                    laboratory_id=self.laboratories["a"].id,
                    name="Archived Buffer",
                    batch_number="LOT-A-ARCH",
                    quantity=1,
                    unit=ReagentUnit.ML.value,
                    min_threshold=5,
                    storage_location="Archive Cabinet A",
                    expiration_date=self.today - timedelta(days=2),
                    archived_at=archived_at,
                    archived_by_id=self.users["admin"].id,
                ),
                "archived_b": Reagent(
                    laboratory_id=self.laboratories["b"].id,
                    name="Archived Standard",
                    batch_number="LOT-B-ARCH",
                    quantity=20,
                    unit=ReagentUnit.G.value,
                    min_threshold=5,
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
                key: reagent.id for key, reagent in self.archived_reagents.items()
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
        self.assertEqual(self.fetch("GET", "/reagents")[0], 401)
        self.assertEqual(
            self.fetch("GET", f"/reagents/{self.reagent_ids['alpha_today']}")[0],
            401,
        )

    def test_all_roles_see_catalog_scope_required_by_policy(self) -> None:
        for user_key in ("admin", "student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.request_as(user_key, "/reagents")
                self.assertEqual(status, 200)
                for reagent in self.reagents.values():
                    self.assertIn(reagent.batch_number.encode(), body)

        status, _, body = self.request_as("laboran", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", body)
        self.assertNotIn(b"LOT-B-01", body)
        self.assertNotIn(b"LOT-C-01", body)
        self.assertNotIn(b"Laboratory B", body)
        self.assertNotIn(b"Laboratory C", body)

    def test_detail_routes_apply_role_scope_and_hide_out_of_scope_ids(self) -> None:
        for user_key in ("admin", "student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.request_as(
                    user_key,
                    f"/reagents/{self.reagent_ids['alpha_lab_b']}",
                )
                self.assertEqual(status, 200)
                self.assertIn(b"LOT-B-01", body)

        status, _, own_body = self.request_as(
            "laboran",
            f"/reagents/{self.reagent_ids['alpha_today']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", own_body)

        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids["laboran"])
        denied_status, _, denied_body = self.fetch(
            "GET", f"/reagents/{self.reagent_ids['alpha_lab_b']}"
        )
        missing_status, _, missing_body = self.fetch("GET", "/reagents/999999")
        self.assertEqual(denied_status, 404)
        self.assertEqual(missing_status, 404)
        self.assertEqual(denied_body, missing_body)

    def test_detail_displays_batch_inventory_and_alerts(self) -> None:
        status, _, body = self.request_as(
            "student",
            f"/reagents/{self.reagent_ids['alpha_today']}",
        )
        self.assertEqual(status, 200)
        for field in (
            b"Alpha Buffer",
            b"Batch LOT-A-TODAY",
            b"10.0 mL",
            b"Minimum stock threshold",
            b"Laboratory A",
            b"Cabinet A",
            b"Low stock",
            b"Approaching expiry (within 30 days)",
        ):
            self.assertIn(field, body)

    def test_laboran_scope_includes_zero_assignments_and_only_scoped_lab_options(self) -> None:
        status, _, body = self.request_as("unassigned_laboran", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"No reagent batches are available", body)
        self.assertNotIn(b"Laboratory A", body)
        self.assertNotIn(b"Laboratory B", body)
        self.assertNotIn(b"Laboratory C", body)

        status, _, body = self.request_as("laboran", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"Laboratory A", body)
        self.assertNotIn(b"Laboratory B", body)
        self.assertNotIn(b"Laboratory C", body)

    def test_current_assignment_changes_catalog_access(self) -> None:
        self.client = ASGIClient(self.app)
        self.set_identity(self.user_ids["laboran"])
        before = self.fetch("GET", "/reagents")[2]
        self.assertNotIn(b"LOT-B-01", before)

        with self.app.state.session_factory() as session:
            session.add(
                UserLaboratory(
                    user_id=self.user_ids["laboran"],
                    laboratory_id=self.laboratory_ids["b"],
                )
            )
            session.commit()

        after = self.fetch("GET", "/reagents")[2]
        self.assertIn(b"LOT-B-01", after)
        self.assertIn(b"Laboratory B", after)

    def test_forged_identity_and_scope_query_parameters_do_not_expand_access(self) -> None:
        query = urlencode(
            {
                "role": UserRole.ADMIN.value,
                "user_id": self.user_ids["admin"],
                "laboratory_assignment": self.laboratory_ids["b"],
            }
        )
        status, _, body = self.request_as("laboran", f"/reagents?{query}")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", body)
        self.assertNotIn(b"LOT-B-01", body)
        self.assertNotIn(b"Laboratory B", body)

        status, _, body = self.request_as(
            "laboran",
            f"/reagents?laboratory_id={self.laboratory_ids['b']}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"No reagent batches match these filters", body)
        self.assertNotIn(b"LOT-B-01", body)
        self.assertNotIn(b"Laboratory B", body)

    def test_name_and_batch_search_are_trimmed_case_insensitive_and_literal(self) -> None:
        status, _, name_body = self.request_as(
            "student", "/reagents?search=%20%20aLpHa%20bUfFeR%20%20"
        )
        self.assertEqual(status, 200)
        for batch_number in (b"LOT-A-TODAY", b"LOT-A-30", b"LOT-B-01"):
            self.assertIn(batch_number, name_body)
        self.assertIn(b'value="aLpHa bUfFeR"', name_body)
        self.assertNotIn(b"LOT-A-YESTERDAY", name_body)

        status, _, batch_body = self.request_as(
            "student", "/reagents?search=lot-b-01"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-B-01", batch_body)
        self.assertNotIn(b"LOT-A-30", batch_body)

        literal_query = urlencode({"search": "100% _Control"})
        status, _, literal_body = self.request_as(
            "student", f"/reagents?{literal_query}"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"BATCH-100%_A", literal_body)
        self.assertNotIn(b"LOT-A-TODAY", literal_body)

    def test_laboratory_unit_and_combined_filters(self) -> None:
        query = urlencode(
            {
                "laboratory_id": self.laboratory_ids["a"],
                "unit": ReagentUnit.G.value,
                "stock_status": "sufficient",
                "expiry_status": "expired",
                "search": "beta",
            }
        )
        status, _, body = self.request_as("researcher", f"/reagents?{query}")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-YESTERDAY", body)
        self.assertNotIn(b"LOT-A-TODAY", body)
        self.assertNotIn(b"LOT-A-31", body)
        self.assertIn(b'value="g" selected', body)
        self.assertIn(b'value="expired" selected', body)

        status, _, body = self.request_as(
            "admin", f"/reagents?unit={ReagentUnit.BOTTLE.value}"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"BATCH-100%_A", body)
        self.assertNotIn(b"LOT-A-TODAY", body)

    def test_low_stock_filter_includes_equal_and_below_threshold_only(self) -> None:
        status, _, low_body = self.request_as("admin", "/reagents?stock_status=low")
        self.assertEqual(status, 200)
        for batch_number in (
            b"LOT-A-TODAY",
            b"LOT-A-30",
            b"LOT-B-01",
            b"BATCH-100%_A",
        ):
            self.assertIn(batch_number, low_body)
        self.assertNotIn(b"LOT-A-YESTERDAY", low_body)
        self.assertNotIn(b"LOT-A-31", low_body)

        status, _, sufficient_body = self.request_as(
            "admin", "/reagents?stock_status=sufficient"
        )
        self.assertEqual(status, 200)
        for batch_number in (b"LOT-A-YESTERDAY", b"LOT-A-31", b"LOT-C-01"):
            self.assertIn(batch_number, sufficient_body)
        self.assertNotIn(b"LOT-A-TODAY", sufficient_body)

    def test_expiry_filter_boundaries_are_mutually_exclusive(self) -> None:
        expected = {
            "expired": (
                b"LOT-A-YESTERDAY",
                (b"LOT-A-TODAY", b"LOT-A-30", b"LOT-A-31"),
            ),
            "approaching": (
                b"LOT-A-TODAY",
                (b"LOT-A-YESTERDAY", b"LOT-A-31"),
            ),
            "valid": (
                b"LOT-A-31",
                (b"LOT-A-YESTERDAY", b"LOT-A-TODAY", b"LOT-A-30"),
            ),
        }
        for expiry_status, (included, excluded) in expected.items():
            with self.subTest(expiry_status=expiry_status):
                status, _, body = self.request_as(
                    "admin", f"/reagents?expiry_status={expiry_status}"
                )
                self.assertEqual(status, 200)
                self.assertIn(included, body)
                for batch_number in excluded:
                    self.assertNotIn(batch_number, body)

        status, _, today_body = self.request_as(
            "admin", "/reagents?expiry_status=approaching&search=LOT-A-TODAY"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Approaching expiry", today_body)
        self.assertNotIn(b"Expired</span>", today_body)

        status, _, day_30_body = self.request_as(
            "admin", "/reagents?expiry_status=approaching&search=LOT-A-30"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-30", day_30_body)

        status, _, yesterday_body = self.request_as(
            "admin", "/reagents?expiry_status=expired&search=LOT-A-YESTERDAY"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Expired", yesterday_body)

        status, _, day_31_body = self.request_as(
            "admin", "/reagents?expiry_status=valid&search=LOT-A-31"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Valid", day_31_body)

    def test_same_name_batches_remain_individual_and_default_order_is_stable(self) -> None:
        status, _, body = self.request_as("admin", "/reagents")
        self.assertEqual(status, 200)
        expected_order = [
            b"LOT-A-YESTERDAY",
            b"LOT-A-TODAY",
            b"LOT-A-30",
            b"LOT-B-01",
            b"BATCH-100%_A",
            b"LOT-C-01",
            b"LOT-A-31",
        ]
        positions = [body.index(batch_number) for batch_number in expected_order]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(body.count(b"Alpha Buffer"), 3)
        self.assertEqual(body.count(b"Batch LOT-A-TODAY"), 1)
        self.assertEqual(body.count(b"Batch LOT-A-30"), 1)
        self.assertEqual(body.count(b"Batch LOT-B-01"), 1)

        status, _, name_order_body = self.request_as("admin", "/reagents?sort=name")
        self.assertEqual(status, 200)
        self.assertIn(b'value="name" selected', name_order_body)
        self.assertLess(
            name_order_body.index(b"Batch LOT-A-30"),
            name_order_body.index(b"Batch LOT-A-TODAY"),
        )

    def test_blank_optional_filters_behave_as_absent(self) -> None:
        blank_query = urlencode(
            {
                "search": "",
                "laboratory_id": "",
                "unit": "",
                "stock_status": "",
                "expiry_status": "",
                "sort": "",
                "archive_status": "",
            }
        )
        status, _, body = self.request_as("admin", f"/reagents?{blank_query}")
        self.assertEqual(status, 200)
        for reagent in self.reagents.values():
            self.assertIn(reagent.batch_number.encode(), body)
        self.assertNotIn(b"LOT-A-ARCH", body)
        self.assertNotIn(b"LOT-B-ARCH", body)
        self.assertIn(b'value="expiry" selected', body)
        self.assertIn(b'value="active" selected', body)

        whitespace_query = urlencode(
            {
                "laboratory_id": " ",
                "unit": " ",
                "stock_status": " ",
                "expiry_status": " ",
                "sort": " ",
                "archive_status": " ",
            }
        )
        status, _, whitespace_body = self.request_as(
            "admin",
            f"/reagents?{whitespace_query}",
        )
        self.assertEqual(status, 200)
        for reagent in self.reagents.values():
            self.assertIn(reagent.batch_number.encode(), whitespace_body)
        self.assertNotIn(b"LOT-A-ARCH", whitespace_body)
        self.assertNotIn(b"LOT-B-ARCH", whitespace_body)
        self.assertIn(b'value="expiry" selected', whitespace_body)
        self.assertIn(b'value="active" selected', whitespace_body)

    def test_blank_filters_keep_role_scope_and_archive_defaults(self) -> None:
        blank_query = urlencode(
            {
                "laboratory_id": "",
                "unit": "",
                "stock_status": "",
                "expiry_status": "",
                "sort": "",
                "archive_status": "",
            }
        )
        status, _, laboran_body = self.request_as(
            "laboran",
            f"/reagents?{blank_query}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", laboran_body)
        self.assertNotIn(b"LOT-B-01", laboran_body)
        self.assertNotIn(b"LOT-C-01", laboran_body)
        self.assertNotIn(b"LOT-A-ARCH", laboran_body)
        self.assertNotIn(b"Laboratory B", laboran_body)

        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                status, _, body = self.request_as(
                    user_key,
                    f"/reagents?{blank_query}",
                )
                self.assertEqual(status, 200)
                self.assertIn(b"LOT-A-TODAY", body)
                self.assertNotIn(b"LOT-A-ARCH", body)
                self.assertNotIn(b"LOT-B-ARCH", body)

    def test_invalid_filters_and_oversized_search_return_422(self) -> None:
        queries = (
            "laboratory_id=not-a-number",
            "laboratory_id=0",
            "unit=UNKNOWN",
            "stock_status=UNKNOWN",
            "expiry_status=UNKNOWN",
            "sort=quantity",
            "archive_status=UNKNOWN",
            f"search={'x' * 101}",
        )
        for query in queries:
            with self.subTest(query=query):
                status, _, _ = self.request_as("student", f"/reagents?{query}")
                self.assertEqual(status, 422)

    def test_empty_results_and_selected_filters_are_rendered(self) -> None:
        status, _, body = self.request_as(
            "student",
            f"/reagents?laboratory_id={self.laboratory_ids['a']}&unit={ReagentUnit.KG.value}",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"No reagent batches match these filters", body)
        self.assertIn(f'value="{self.laboratory_ids["a"]}" selected'.encode(), body)
        self.assertIn(b'value="kg" selected', body)
        self.assertIn(b'href="/reagents"', body)

    def test_archive_filter_defaults_to_active_and_management_can_select_all(self) -> None:
        status, _, default_body = self.request_as("admin", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", default_body)
        self.assertNotIn(b"LOT-A-ARCH", default_body)
        self.assertNotIn(b"LOT-B-ARCH", default_body)
        self.assertIn(b'name="archive_status"', default_body)
        self.assertIn(b'value="active" selected', default_body)

        status, _, archived_body = self.request_as(
            "admin", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", archived_body)
        self.assertIn(b"LOT-B-ARCH", archived_body)
        self.assertNotIn(b"LOT-A-TODAY", archived_body)
        self.assertIn(b'value="archived" selected', archived_body)
        self.assertIn(b">Archived</span>", archived_body)
        self.assertIn(b'href="/reagents"', archived_body)

        status, _, all_body = self.request_as("admin", "/reagents?archive_status=all")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", all_body)
        self.assertIn(b"LOT-B-ARCH", all_body)
        self.assertIn(b"LOT-A-TODAY", all_body)
        self.assertIn(b'value="all" selected', all_body)

        status, _, active_body = self.request_as(
            "admin", "/reagents?archive_status=active"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", active_body)
        self.assertNotIn(b"LOT-A-ARCH", active_body)
        self.assertNotIn(b"LOT-B-ARCH", active_body)

    def test_laboran_archive_filter_stays_within_assigned_laboratories(self) -> None:
        status, _, default_body = self.request_as("laboran", "/reagents")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-TODAY", default_body)
        self.assertNotIn(b"LOT-A-ARCH", default_body)

        status, _, archived_body = self.request_as(
            "laboran", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", archived_body)
        self.assertNotIn(b"LOT-B-ARCH", archived_body)
        self.assertNotIn(b"LOT-A-TODAY", archived_body)
        self.assertNotIn(b"Laboratory B", archived_body)

        status, _, all_body = self.request_as("laboran", "/reagents?archive_status=all")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", all_body)
        self.assertIn(b"LOT-A-TODAY", all_body)
        self.assertNotIn(b"LOT-B-ARCH", all_body)
        self.assertNotIn(b"LOT-B-01", all_body)

    def test_students_and_researchers_cannot_expose_archived_reagents(self) -> None:
        for user_key in ("student", "researcher"):
            for query in ("", "?archive_status=archived", "?archive_status=all"):
                with self.subTest(user=user_key, query=query):
                    status, _, body = self.request_as(user_key, f"/reagents{query}")
                    self.assertEqual(status, 200)
                    self.assertIn(b"LOT-A-TODAY", body)
                    self.assertNotIn(b"LOT-A-ARCH", body)
                    self.assertNotIn(b"LOT-B-ARCH", body)
                    self.assertNotIn(b'name="archive_status"', body)

    def test_archived_reagent_detail_is_hidden_from_students_and_researchers(self) -> None:
        for user_key in ("student", "researcher"):
            with self.subTest(user=user_key):
                self.client = ASGIClient(self.app)
                self.set_identity(self.user_ids[user_key])
                archived_status, _, archived_body = self.fetch(
                    "GET", f"/reagents/{self.archived_reagent_ids['archived_a']}"
                )
                missing_status, _, missing_body = self.fetch("GET", "/reagents/999999")
                self.assertEqual(archived_status, 404)
                self.assertEqual(missing_status, 404)
                self.assertEqual(archived_body, missing_body)

    def test_archived_reagent_badge_banner_and_alerts_are_preserved(self) -> None:
        status, _, list_body = self.request_as(
            "admin", "/reagents?archive_status=archived"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", list_body)
        self.assertIn(b">Archived</span>", list_body)
        self.assertIn(b"Low stock</span>", list_body)
        self.assertIn(b"Expired</span>", list_body)

        status, _, detail_body = self.request_as(
            "admin", f"/reagents/{self.archived_reagent_ids['archived_a']}"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"Archived reagent batch", detail_body)
        self.assertIn(b"2026-10-06", detail_body)
        self.assertIn(b"cannot be edited", detail_body)
        self.assertIn(b"Low stock", detail_body)
        self.assertIn(b"Expired", detail_body)
        self.assertIn(b"1.0 mL", detail_body)
        self.assertIn(b"Minimum stock threshold", detail_body)
        self.assertNotIn(b">Edit<", detail_body)
        self.assertNotIn(b">Archive<", detail_body)

    def test_archive_status_composes_with_search_alerts_and_sorting(self) -> None:
        query = urlencode(
            {
                "archive_status": "archived",
                "stock_status": "low",
                "expiry_status": "expired",
                "search": "archived",
            }
        )
        status, _, body = self.request_as("admin", f"/reagents?{query}")
        self.assertEqual(status, 200)
        self.assertIn(b"LOT-A-ARCH", body)
        self.assertNotIn(b"LOT-B-ARCH", body)
        self.assertNotIn(b"LOT-A-YESTERDAY", body)
        self.assertIn(b"Low stock</span>", body)
        self.assertIn(b"Expired</span>", body)

        status, _, name_body = self.request_as(
            "admin", "/reagents?archive_status=archived&sort=name"
        )
        self.assertEqual(status, 200)
        self.assertIn(b'value="name" selected', name_body)
        self.assertLess(
            name_body.index(b"LOT-A-ARCH"),
            name_body.index(b"LOT-B-ARCH"),
        )


if __name__ == "__main__":
    unittest.main()