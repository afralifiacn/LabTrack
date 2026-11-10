import asyncio
from datetime import timedelta
import unittest

from fastapi import Request
from fastapi.responses import PlainTextResponse
from starlette.middleware.sessions import SessionMiddleware

from app.core.config import (
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    Settings,
    validate_secret_key,
)
from app.core.database import create_database_engine
from app.factory import create_app


VALID_SECRET_KEY = "LabTrack-test-session-key-2026-11-10-abcdef"


class SessionConfigurationTests(unittest.TestCase):
    def make_app(
        self,
        *,
        environment: str = "development",
        host: str = "127.0.0.1",
        local_http_development: bool = False,
        secret_key: str | None = VALID_SECRET_KEY,
    ):
        settings = Settings(
            _env_file=None,
            SECRET_KEY=secret_key,
            DATABASE_URL="sqlite:///:memory:",
            ENVIRONMENT=environment,
            HOST=host,
            LOCAL_HTTP_DEVELOPMENT=local_http_development,
        )
        engine = create_database_engine(settings.DATABASE_URL)
        return create_app(settings, engine), engine

    def tearDown(self) -> None:
        for engine in getattr(self, "engines", []):
            engine.dispose()
        self.engines = []

    def make_app_for_test(self, **kwargs):
        app, engine = self.make_app(**kwargs)
        if not hasattr(self, "engines"):
            self.engines = []
        self.engines.append(engine)
        return app, engine

    def test_valid_secret_is_accepted(self) -> None:
        self.assertEqual(validate_secret_key(VALID_SECRET_KEY), VALID_SECRET_KEY)
        app, _engine = self.make_app_for_test()
        self.assertIsNotNone(app)

    def test_missing_secret_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "SECRET_KEY must be configured"):
            validate_secret_key(None)
        settings = Settings(_env_file=None, SECRET_KEY=None)
        engine = create_database_engine("sqlite:///:memory:")
        with self.assertRaisesRegex(ValueError, "SECRET_KEY must be configured"):
            create_app(settings, engine)
        engine.dispose()

    def test_known_placeholder_secret_is_rejected(self) -> None:
        placeholder = "dev-insecure-secret-key-change-in-production-labtrack-ffui"
        with self.assertRaisesRegex(ValueError, "placeholder"):
            validate_secret_key(placeholder)

    def test_short_secret_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "32 UTF-8 bytes"):
            validate_secret_key("short-key")

    def test_session_middleware_cookie_options_and_maximum_age(self) -> None:
        app, _engine = self.make_app_for_test(local_http_development=True)
        middleware = next(
            item for item in app.user_middleware if item.cls is SessionMiddleware
        )
        self.assertEqual(middleware.kwargs["secret_key"], VALID_SECRET_KEY)
        self.assertEqual(middleware.kwargs["session_cookie"], SESSION_COOKIE_NAME)
        self.assertEqual(middleware.kwargs["max_age"], SESSION_MAX_AGE_SECONDS)
        self.assertEqual(SESSION_MAX_AGE_SECONDS, int(timedelta(hours=8).total_seconds()))
        self.assertEqual(middleware.kwargs["same_site"], "lax")
        self.assertFalse(middleware.kwargs["https_only"])

    def test_cookie_is_httponly_and_secure_outside_development(self) -> None:
        app, _engine = self.make_app_for_test(environment="production")

        async def set_test_session(request: Request):
            request.session["probe"] = "session-infrastructure-only"
            return PlainTextResponse("ok")

        app.add_api_route("/_session-probe", set_test_session, methods=["GET"])
        status_code, headers = asyncio.run(self.asgi_get(app, "/_session-probe"))
        cookie = headers[b"set-cookie"].decode().lower()

        self.assertEqual(status_code, 200)
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        self.assertIn("secure", cookie)
        self.assertIn(f"max-age={SESSION_MAX_AGE_SECONDS}", cookie)
        self.assertNotIn("password", cookie)
        self.assertNotIn("role", cookie)

    def test_secure_cookie_is_used_for_nonlocal_development_bindings(self) -> None:
        app, _engine = self.make_app_for_test(environment="development", host="0.0.0.0")
        middleware = next(
            item for item in app.user_middleware if item.cls is SessionMiddleware
        )
        self.assertTrue(middleware.kwargs["https_only"])

    def test_secure_cookie_is_default_and_local_http_opt_out_is_restricted(self) -> None:
        app, _engine = self.make_app_for_test()
        middleware = next(
            item for item in app.user_middleware if item.cls is SessionMiddleware
        )
        self.assertTrue(middleware.kwargs["https_only"])

        settings = Settings(
            _env_file=None,
            SECRET_KEY=VALID_SECRET_KEY,
            ENVIRONMENT="production",
            HOST="127.0.0.1",
            LOCAL_HTTP_DEVELOPMENT=True,
        )
        engine = create_database_engine("sqlite:///:memory:")
        with self.assertRaisesRegex(ValueError, "loopback host"):
            create_app(settings, engine)
        engine.dispose()

    def test_database_engine_is_injected_and_public_routes_remain_open(self) -> None:
        app, engine = self.make_app_for_test()
        self.assertIs(app.state.database_engine, engine)
        self.assertIs(app.state.session_factory.kw["bind"], engine)

        async def startup_and_shutdown() -> None:
            for callback in app.router.on_startup:
                await callback()
            for callback in app.router.on_shutdown:
                await callback()

        asyncio.run(startup_and_shutdown())
        health_status, _ = asyncio.run(self.asgi_get(app, "/health"))
        home_status, _ = asyncio.run(self.asgi_get(app, "/"))
        self.assertEqual(health_status, 200)
        self.assertEqual(home_status, 200)

    async def asgi_get(self, app, path: str) -> tuple[int, dict[bytes, bytes]]:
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
        response_start = next(
            message for message in messages if message["type"] == "http.response.start"
        )
        return response_start["status"], dict(response_start["headers"])


if __name__ == "__main__":
    unittest.main()