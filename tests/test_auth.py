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
        settings = Settings(
            _env_file=None,
            SECRET_KEY=VALID_SECRET_KEY,
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT="development",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
        )
        self.engine = create_database_engine(settings.DATABASE_URL)
        Base.metadata.create_all(self.engine)
        self.app = create_app(settings, self.engine)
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

        async def inspect_session(request: Request):
            return JSONResponse(dict(request.session))

        async def seed_old_session(request: Request):
            request.session.update(
                {"legacy": "discard", "email": "old@example.test", "user_id": -1}
            )
            return PlainTextResponse("seeded")

        self.app.add_api_route("/_test/session", inspect_session, methods=["GET"])
        self.app.add_api_route("/_test/seed-session", seed_old_session, methods=["GET"])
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
