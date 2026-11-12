import asyncio
import json
import re
import secrets
import unittest
from http.cookies import SimpleCookie
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import event, select

from app.core.config import Settings
from app.core.database import Base, create_database_engine
from app.core.security import hash_password, verify_password
from app.factory import create_app
from app.models import User, UserRole
from app.routers.auth import (
    AUTH_USER_SESSION_KEY,
    DEFAULT_NEXT_PATH,
    safe_next_path,
)


VALID_SECRET_KEY = "LabTrack-test-auth-key-2026-11-10-abcdef"
TEST_PASSWORD = "auth-test-password"
CSRF_INPUT_PATTERN = re.compile(r'name="csrf_token" value="([^"]+)"')
NAV_NAME_PATTERN = re.compile(rb'data-testid="nav-user-name">([^<]*)<')
NAV_ROLE_PATTERN = re.compile(rb'data-testid="nav-user-role">([^<]*)<')
NAV_CSRF_PATTERN = re.compile(rb"name='csrf_token' value=\"([^\"]+)\"")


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


class AuthenticationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = Settings(
            _env_file=None,
            SECRET_KEY=VALID_SECRET_KEY,
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT="development",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
        )
        self.engine = create_database_engine(self.settings.DATABASE_URL)
        Base.metadata.create_all(self.engine)
        self.app = create_app(self.settings, self.engine)
        with self.app.state.session_factory() as session:
            self.user = User(
                name="Auth Test User",
                email="user@example.test",
                password_hash=hash_password(TEST_PASSWORD),
                role=UserRole.STUDENT,
            )
            session.add(self.user)
            session.commit()
            self.user_id = self.user.id
            self.user_hash = self.user.password_hash
            demo_users = (
                ("admin@ui.ac.id", UserRole.ADMIN),
                ("laboran@ui.ac.id", UserRole.LAB_ASSISTANT),
                ("student@ui.ac.id", UserRole.STUDENT),
                ("researcher@ui.ac.id", UserRole.RESEARCHER),
            )
            self.demo_user_ids = {}
            for email, role in demo_users:
                demo_user = User(
                    name=f"Demo {role.value}",
                    email=email,
                    password_hash=hash_password(TEST_PASSWORD),
                    role=role,
                )
                session.add(demo_user)
                session.flush()
                self.demo_user_ids[email] = demo_user.id
            session.commit()

        async def inspect_session(request: Request):
            return JSONResponse(dict(request.session))

        async def seed_old_session(request: Request):
            request.session.update(
                {"legacy": "discard", "email": "old@example.test", "user_id": -1}
            )
            return PlainTextResponse("seeded")

        async def set_test_identity(request: Request):
            form = await request.form()
            request.session.clear()
            raw_user_id = form.get("user_id")
            if isinstance(raw_user_id, str):
                try:
                    request.session[AUTH_USER_SESSION_KEY] = int(raw_user_id)
                except ValueError:
                    request.session[AUTH_USER_SESSION_KEY] = raw_user_id
            for key in ("role", "name"):
                value = form.get(key)
                if isinstance(value, str):
                    request.session[key] = value
            return PlainTextResponse("session set")

        self.app.add_api_route("/_test/session", inspect_session, methods=["GET"])
        self.app.add_api_route("/_test/seed-session", seed_old_session, methods=["GET"])
        self.app.add_api_route("/_test/identity", set_test_identity, methods=["POST"])
        self.client = ASGIClient(self.app)

    def tearDown(self) -> None:
        self.engine.dispose()

    def fetch(self, method: str, path: str, form: dict | None = None):
        return asyncio.run(self.client.request(method, path, form))

    def get_csrf_token(self) -> str:
        response = self.fetch("GET", "/login")
        status, body = response[0], response[2]
        self.assertEqual(status, 200)
        match = CSRF_INPUT_PATTERN.search(body.decode("utf-8"))
        self.assertIsNotNone(match)
        return match.group(1)

    def session_state(self) -> dict:
        response = self.fetch("GET", "/_test/session")
        status, body = response[0], response[2]
        self.assertEqual(status, 200)
        return json.loads(body)

    def post_login(self, token: str, **fields):
        return self.fetch(
            "POST",
            "/login",
            {"csrf_token": token, **fields},
        )

    def post_demo_login(self, token: str | None = None, **fields):
        form = dict(fields)
        if token is not None:
            form["csrf_token"] = token
        return self.fetch("POST", "/demo-login", form)

    def enable_demo_login(self, *, environment: str = "development") -> None:
        self.settings.DEMO_LOGIN_ENABLED = True
        self.settings.ENVIRONMENT = environment

    def set_identity(
        self,
        user_id: int | str | None = None,
        *,
        role: str | None = None,
        name: str | None = None,
    ) -> None:
        form: dict[str, str] = {}
        if user_id is not None:
            form["user_id"] = str(user_id)
        if role is not None:
            form["role"] = role
        if name is not None:
            form["name"] = name
        self.fetch("POST", "/_test/identity", form)

    def nav_identity(self, body: bytes) -> tuple[str, str] | None:
        name_match = NAV_NAME_PATTERN.search(body)
        role_match = NAV_ROLE_PATTERN.search(body)
        if name_match is None or role_match is None:
            return None
        return name_match.group(1).decode(), role_match.group(1).decode()

    def test_demo_login_defaults_to_disabled_and_controls_are_hidden(self) -> None:
        self.assertFalse(Settings.model_fields["DEMO_LOGIN_ENABLED"].default)
        response = self.fetch("GET", "/login")
        self.assertNotIn(b"Demo Login", response[2])
        self.assertNotIn(b'name="account_key"', response[2])

    def test_demo_login_controls_require_flag_and_permitted_environment(self) -> None:
        self.settings.DEMO_LOGIN_ENABLED = True
        self.settings.ENVIRONMENT = "production"
        production_page = self.fetch("GET", "/login")[2]
        self.assertNotIn(b'name="account_key"', production_page)

        self.enable_demo_login(environment="  DeVeLoPmEnT ")
        enabled_page = self.fetch("GET", "/login")[2]
        for label, key in (
            (b"Admin", b"admin"),
            (b"Laboran", b"laboran"),
            (b"Student", b"student"),
            (b"Researcher", b"researcher"),
        ):
            with self.subTest(account=key):
                self.assertIn(label, enabled_page)
                self.assertIn(b'name="account_key" value="' + key + b'"', enabled_page)
        self.assertEqual(enabled_page.count(b'action="/demo-login"'), 4)
        self.assertEqual(enabled_page.count(b'name="csrf_token"'), 5)

    def test_demo_login_gate_rejects_disabled_and_unpermitted_environments_before_queries(self) -> None:
        cases = (
            (False, "development"),
            (True, "production"),
            (False, "production"),
            (True, "staging"),
            (True, ""),
        )
        for enabled, environment in cases:
            with self.subTest(enabled=enabled, environment=environment):
                self.settings.DEMO_LOGIN_ENABLED = enabled
                self.settings.ENVIRONMENT = environment
                token = self.get_csrf_token()
                statements = []

                def record_statement(_conn, _cursor, statement, _parameters, _context, _many):
                    statements.append(statement)

                event.listen(self.engine, "before_cursor_execute", record_statement)
                try:
                    response = self.post_demo_login(token, account_key="admin")
                finally:
                    event.remove(self.engine, "before_cursor_execute", record_statement)

                self.assertEqual(response[0], 404)
                self.assertEqual(statements, [])

    def test_demo_login_accepts_development_and_demo_environments(self) -> None:
        for environment in ("development", "demo"):
            with self.subTest(environment=environment):
                self.enable_demo_login(environment=environment)
                response = self.post_demo_login(
                    self.get_csrf_token(),
                    account_key="student",
                )
                self.assertEqual(response[0], 303)

    def test_each_allowlisted_demo_account_authenticates_with_rotated_clean_session(self) -> None:
        self.enable_demo_login()
        accounts = (
            ("admin", "admin@ui.ac.id"),
            ("laboran", "laboran@ui.ac.id"),
            ("student", "student@ui.ac.id"),
            ("researcher", "researcher@ui.ac.id"),
        )
        for account_key, email in accounts:
            with self.subTest(account_key=account_key):
                self.fetch("GET", "/_test/seed-session")
                old_token = self.get_csrf_token()
                response = self.post_demo_login(
                    old_token,
                    account_key=account_key,
                    next="/equipment?view=mine",
                )
                state = self.session_state()

                self.assertEqual(response[0], 303)
                self.assertEqual(response[1][b"location"], b"/equipment?view=mine")
                self.assertEqual(set(state), {AUTH_USER_SESSION_KEY, "csrf_token"})
                self.assertEqual(state[AUTH_USER_SESSION_KEY], self.demo_user_ids[email])
                self.assertNotEqual(state["csrf_token"], old_token)

    def test_demo_login_rejects_unknown_key_missing_account_and_role_mismatch(self) -> None:
        self.enable_demo_login()
        token = self.get_csrf_token()
        unknown = self.post_demo_login(token, account_key="superuser")
        self.assertEqual(unknown[0], 401)

        with self.app.state.session_factory() as session:
            missing_user = session.scalar(
                select(User).where(User.email == "admin@ui.ac.id")
            )
            session.delete(missing_user)
            session.commit()
        missing = self.post_demo_login(token, account_key="admin")
        self.assertEqual(missing[0], 401)

        with self.app.state.session_factory() as session:
            laboran = session.scalar(
                select(User).where(User.email == "laboran@ui.ac.id")
            )
            laboran.role = UserRole.STUDENT.value
            session.commit()
        mismatch = self.post_demo_login(token, account_key="laboran")
        self.assertEqual(mismatch[0], 401)

    def test_demo_login_ignores_client_identity_fields(self) -> None:
        self.enable_demo_login()
        response = self.post_demo_login(
            self.get_csrf_token(),
            account_key="student",
            email="admin@ui.ac.id",
            role="ADMIN",
            user_id=str(self.demo_user_ids["admin@ui.ac.id"]),
        )
        state = self.session_state()

        self.assertEqual(response[0], 303)
        self.assertEqual(
            state[AUTH_USER_SESSION_KEY], self.demo_user_ids["student@ui.ac.id"]
        )

    def test_demo_login_sanitizes_unsafe_next_path(self) -> None:
        self.enable_demo_login()
        response = self.post_demo_login(
            self.get_csrf_token(),
            account_key="student",
            next="https://example.test/",
        )

        self.assertEqual(response[0], 303)
        self.assertEqual(response[1][b"location"], DEFAULT_NEXT_PATH.encode())

    def test_demo_login_rejects_missing_malformed_and_invalid_csrf_tokens(self) -> None:
        self.enable_demo_login()
        self.get_csrf_token()
        missing = self.post_demo_login(account_key="admin")
        malformed = self.post_demo_login("not-a-token", account_key="admin")
        invalid = self.post_demo_login("A" * 43, account_key="admin")

        self.assertEqual(missing[0], 403)
        self.assertEqual(malformed[0], 403)
        self.assertEqual(invalid[0], 403)

    def test_demo_login_performs_no_database_writes(self) -> None:
        self.enable_demo_login()
        token = self.get_csrf_token()
        statements = []

        def record_statement(_conn, _cursor, statement, _parameters, _context, _many):
            statements.append(statement.lstrip().split(maxsplit=1)[0].upper())

        event.listen(self.engine, "before_cursor_execute", record_statement)
        try:
            response = self.post_demo_login(token, account_key="researcher")
        finally:
            event.remove(self.engine, "before_cursor_execute", record_statement)

        self.assertEqual(response[0], 303)
        self.assertTrue(statements)
        self.assertTrue(all(statement == "SELECT" for statement in statements))

    def test_login_form_establishes_csrf_token(self) -> None:
        response = self.fetch("GET", "/login")
        status, body = response[0], response[2]
        self.assertEqual(status, 200)
        self.assertIn(b'name="email"', body)
        self.assertIn(b'name="password"', body)
        self.assertIsNotNone(CSRF_INPUT_PATTERN.search(body.decode("utf-8")))
        self.assertEqual(set(self.session_state()), {"csrf_token"})

    def test_correct_credentials_normalize_email_and_rotate_session(self) -> None:
        self.fetch("GET", "/_test/seed-session")
        old_token = self.get_csrf_token()
        response = self.post_login(
            old_token,
            email="  USER@Example.Test ",
            password=TEST_PASSWORD,
            next="/equipment?view=mine",
        )
        status, headers = response[0], response[1]
        state = self.session_state()

        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/equipment?view=mine")
        self.assertEqual(set(state), {AUTH_USER_SESSION_KEY, "csrf_token"})
        self.assertEqual(state[AUTH_USER_SESSION_KEY], self.user_id)
        self.assertNotEqual(state["csrf_token"], old_token)
        self.assertNotIn(TEST_PASSWORD, str(state))
        self.assertNotIn("password_hash", state)
        self.assertNotIn("email", state)
        self.assertNotIn("role", state)

    def test_incorrect_password_and_unknown_email_share_generic_error(self) -> None:
        token = self.get_csrf_token()
        wrong_password = self.post_login(
            token,
            email="user@example.test",
            password="incorrect-password",
            next="/",
        )
        unknown_email = self.post_login(
            token,
            email="unknown@example.test",
            password=TEST_PASSWORD,
            next="/",
        )

        self.assertEqual(wrong_password[0], 401)
        self.assertEqual(unknown_email[0], 401)
        self.assertEqual(wrong_password[2], unknown_email[2])
        self.assertIn(b"Invalid email or password.", wrong_password[2])
        self.assertNotIn(b"unknown@example.test", unknown_email[2])
        self.assertNotIn(TEST_PASSWORD.encode(), wrong_password[2])

    def test_unknown_email_runs_dummy_password_verification(self) -> None:
        token = self.get_csrf_token()
        with patch("app.routers.auth.verify_password", return_value=True) as verifier:
            response = self.post_login(
                token,
                email="unknown@example.test",
                password=TEST_PASSWORD,
            )

        self.assertEqual(response[0], 401)
        verifier.assert_called_once()
        submitted_password, checked_hash = verifier.call_args.args
        self.assertEqual(submitted_password, TEST_PASSWORD)
        self.assertNotEqual(checked_hash, self.user_hash)
        self.assertTrue(checked_hash.startswith("$2b$12$"))
        self.assertNotIn(checked_hash.encode(), response[2])

    def test_overlong_passwords_use_the_verifier_for_known_and_unknown_users(self) -> None:
        overlong_password = "x" * 73
        for email in ("user@example.test", "unknown@example.test"):
            with self.subTest(email=email):
                token = self.get_csrf_token()
                with patch(
                    "app.routers.auth.verify_password",
                    wraps=verify_password,
                ) as verifier:
                    response = self.post_login(
                        token,
                        email=email,
                        password=overlong_password,
                    )

                self.assertEqual(response[0], 401)
                verifier.assert_called_once()
                self.assertEqual(verifier.call_args.args[0], overlong_password)

    def test_missing_credentials_use_generic_error(self) -> None:
        response = self.post_login(self.get_csrf_token())
        self.assertEqual(response[0], 401)
        self.assertIn(b"Invalid email or password.", response[2])

    def test_login_rejects_missing_and_invalid_csrf_tokens(self) -> None:
        missing = self.fetch(
            "POST", "/login", {"email": "user@example.test", "password": TEST_PASSWORD}
        )
        self.get_csrf_token()
        invalid = self.post_login(
            "invalid-token", email="user@example.test", password=TEST_PASSWORD
        )

        self.assertEqual(missing[0], 403)
        self.assertEqual(invalid[0], 403)

    def test_valid_csrf_token_proceeds_and_uses_constant_time_comparison(self) -> None:
        token = self.get_csrf_token()
        with patch(
            "app.core.security.secrets.compare_digest",
            wraps=secrets.compare_digest,
        ) as compare_digest:
            response = self.post_login(
                token,
                email="user@example.test",
                password=TEST_PASSWORD,
            )
        self.assertEqual(response[0], 303)
        compare_digest.assert_called_once_with(token, token)

    def test_logout_requires_csrf_and_is_not_a_get_endpoint(self) -> None:
        self.get_csrf_token()
        missing = self.fetch("POST", "/logout", {})
        invalid = self.fetch("POST", "/logout", {"csrf_token": "bad-token"})
        get_logout = self.fetch("GET", "/logout")

        self.assertEqual(missing[0], 403)
        self.assertEqual(invalid[0], 403)
        self.assertEqual(get_logout[0], 405)

    def test_logout_clears_identity_and_rotates_csrf_token(self) -> None:
        login_token = self.get_csrf_token()
        self.assertEqual(
            self.post_login(
                login_token,
                email="user@example.test",
                password=TEST_PASSWORD,
            )[0],
            303,
        )
        authenticated_state = self.session_state()
        logout_token = authenticated_state["csrf_token"]

        response = self.fetch(
            "POST", "/logout", {"csrf_token": logout_token}
        )
        status, headers = response[0], response[1]
        logged_out_state = self.session_state()

        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/login")
        self.assertEqual(set(logged_out_state), {"csrf_token"})
        self.assertNotEqual(logged_out_state["csrf_token"], logout_token)

    def test_navigation_shows_database_identity_and_role_labels(self) -> None:
        self.enable_demo_login()
        cases = (
            ("admin", "Demo ADMIN", "Admin"),
            ("laboran", "Demo LAB_ASSISTANT", "Laboran"),
            ("student", "Demo STUDENT", "Student"),
            ("researcher", "Demo RESEARCHER", "Researcher"),
        )
        for account_key, expected_name, expected_role in cases:
            with self.subTest(account=account_key):
                login = self.post_demo_login(
                    self.get_csrf_token(),
                    account_key=account_key,
                )
                self.assertEqual(login[0], 303)

                status, _, body = self.fetch("GET", "/")
                self.assertEqual(status, 200)
                self.assertEqual(
                    self.nav_identity(body),
                    (expected_name, expected_role),
                )
                self.assertIn(b'data-testid="nav-equipment-link"', body)
                self.assertIn(b'data-testid="nav-reagents-link"', body)
                self.assertIn(b'<form method="post" action="/logout"', body)

    def test_navigation_identity_ignores_forged_session_claims(self) -> None:
        student_id = self.demo_user_ids["student@ui.ac.id"]
        admin_id = self.demo_user_ids["admin@ui.ac.id"]

        self.set_identity(
            student_id,
            role=UserRole.ADMIN.value,
            name="Forged Administrator",
        )
        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(self.nav_identity(body), ("Demo STUDENT", "Student"))
        self.assertNotIn(b"Forged Administrator", body)

        self.set_identity(
            admin_id,
            role=UserRole.STUDENT.value,
            name="Forged Student",
        )
        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(self.nav_identity(body), ("Demo ADMIN", "Admin"))
        self.assertNotIn(b"Forged Student", body)

    def test_navigation_logout_posts_with_csrf_and_removes_controls(self) -> None:
        self.enable_demo_login()
        login = self.post_demo_login(
            self.get_csrf_token(),
            account_key="student",
        )
        self.assertEqual(login[0], 303)

        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b'<form method="post" action="/logout"', body)
        token_match = NAV_CSRF_PATTERN.search(body)
        self.assertIsNotNone(token_match)
        logout_token = token_match.group(1).decode()
        self.assertEqual(logout_token, self.session_state()["csrf_token"])

        status, headers, _ = self.fetch(
            "POST",
            "/logout",
            {"csrf_token": logout_token},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/login")

        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIsNone(self.nav_identity(body))
        self.assertNotIn(b'data-testid="nav-logout-form"', body)
        self.assertNotIn(b'data-testid="nav-equipment-link"', body)
        self.assertNotIn(b'data-testid="nav-reagents-link"', body)
        self.assertEqual(self.fetch("GET", "/equipment")[0], 401)
        self.assertEqual(self.fetch("GET", "/reagents")[0], 401)

    def test_unauthenticated_navigation_hides_authenticated_controls(self) -> None:
        for path in ("/", "/login"):
            with self.subTest(path=path):
                status, _, body = self.fetch("GET", path)
                self.assertEqual(status, 200)
                self.assertIsNone(self.nav_identity(body))
                self.assertNotIn(b'data-testid="nav-logout-form"', body)
                self.assertNotIn(b'data-testid="nav-equipment-link"', body)
                self.assertNotIn(b'data-testid="nav-reagents-link"', body)

        self.assertEqual(self.fetch("GET", "/equipment")[0], 401)
        self.assertEqual(self.fetch("GET", "/reagents")[0], 401)

    def test_missing_malformed_stale_and_invalid_identity_hide_navigation(self) -> None:
        cases = (
            ("missing", None),
            ("zero", 0),
            ("negative", -1),
            ("nonnumeric", "not-a-number"),
            ("nonexistent", 999999),
        )
        for label, user_id in cases:
            with self.subTest(identity=label):
                self.set_identity(user_id)
                status, _, body = self.fetch("GET", "/")
                self.assertEqual(status, 200)
                self.assertIsNone(self.nav_identity(body))
                self.assertNotIn(b'data-testid="nav-logout-form"', body)
                self.assertNotIn(b'data-testid="nav-equipment-link"', body)

        student_id = self.demo_user_ids["student@ui.ac.id"]
        with self.app.state.session_factory() as session:
            user = session.get(User, student_id)
            user.role = "UNKNOWN_ROLE"
            session.commit()
        self.set_identity(student_id)
        status, _, body = self.fetch("GET", "/")
        self.assertEqual(status, 200)
        self.assertIsNone(self.nav_identity(body))
        self.assertNotIn(b'data-testid="nav-logout-form"', body)

    def test_safe_next_path_acceptance_and_fallbacks(self) -> None:
        self.assertEqual(safe_next_path("/inventory?filter=available"), "/inventory?filter=available")
        for valid_path in ("/inventory", "/equipment/123"):
            with self.subTest(valid_path=valid_path):
                self.assertEqual(safe_next_path(valid_path), valid_path)
        unsafe_values = (
            "https://example.test/",
            "//example.test/path",
            "///example.test/path",
            "/\\example.test",
            "/%2f%2fexample.test",
            "/bad%escape",
            "/bad%FF",
            "/../inventory",
            "/./inventory",
            "/%2e%2e/inventory",
            "/%2e/inventory",
            "relative/path",
            "/has space",
            None,
        )
        for value in unsafe_values:
            with self.subTest(value=value):
                self.assertEqual(safe_next_path(value), DEFAULT_NEXT_PATH)

    def test_login_form_and_post_reject_unsafe_next_destinations(self) -> None:
        response = self.fetch("GET", "/login?next=%2F%2Fexample.test")
        status, body = response[0], response[2]
        self.assertEqual(status, 200)
        self.assertIn(b'name="next" value="/"', body)

        response = self.post_login(
            self.get_csrf_token(),
            email="user@example.test",
            password=TEST_PASSWORD,
            next="https://example.test/",
        )
        self.assertEqual(response[0], 303)
        self.assertEqual(response[1][b"location"], DEFAULT_NEXT_PATH.encode())

    def test_public_homepage_and_health_endpoint_remain_available(self) -> None:
        home = self.fetch("GET", "/")
        health = self.fetch("GET", "/health")
        self.assertEqual(home[0], 200)
        self.assertEqual(health[0], 200)
        self.assertEqual(json.loads(health[2])["status"], "healthy")


if __name__ == "__main__":
    unittest.main()
