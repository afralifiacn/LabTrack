from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.engine import Engine
from starlette.middleware.sessions import SessionMiddleware

import app.models  # noqa: F401 - Register models with SQLAlchemy metadata
from app.core.config import (
    BASE_DIR,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    Settings,
    validate_secret_key,
)
from app.core.database import create_session_factory
from app.core.flash import pop_flash_messages
from app.core.navigation import build_navigation_context
from app.core.timezone import format_wib
from app.routers import admin
from app.routers import auth
from app.routers import dashboard
from app.routers import equipment
from app.routers import incidents
from app.routers import reagents
from app.routers import reservations


def create_app(settings: Settings, database_engine: Engine) -> FastAPI:
    """Build a LabTrack app with explicitly supplied settings and database."""
    secret_key = validate_secret_key(settings.SECRET_KEY)
    local_http_development = (
        settings.LOCAL_HTTP_DEVELOPMENT
        and settings.ENVIRONMENT.casefold() == "development"
        and settings.HOST.casefold() in {"localhost", "127.0.0.1", "::1"}
    )
    if settings.LOCAL_HTTP_DEVELOPMENT and not local_http_development:
        raise ValueError(
            "LOCAL_HTTP_DEVELOPMENT is allowed only for development on a loopback host."
        )
    app = FastAPI(
        title=settings.PROJECT_NAME,
        description=settings.PROJECT_TITLE,
        version="0.1.0",
        debug=settings.DEBUG,
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret_key,
        session_cookie=SESSION_COOKIE_NAME,
        max_age=SESSION_MAX_AGE_SECONDS,
        same_site="lax",
        https_only=not local_http_development,
    )

    templates_dir = BASE_DIR / "app" / "templates"
    static_dir = BASE_DIR / "app" / "static"
    templates_dir.mkdir(parents=True, exist_ok=True)
    static_dir.mkdir(parents=True, exist_ok=True)

    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    app.state.templates = Jinja2Templates(directory=str(templates_dir))
    app.state.templates.env.globals["pop_flash_messages"] = pop_flash_messages
    app.state.templates.env.filters["wib"] = format_wib
    app.state.templates.context_processors.append(build_navigation_context)
    app.state.settings = settings
    app.state.database_engine = database_engine
    app.state.session_factory = create_session_factory(database_engine)

    @app.on_event("startup")
    async def verify_database_connection() -> None:
        try:
            with database_engine.connect():
                pass
            print("[LabTrack] Database connection verified.")
        except Exception as exc:
            print(f"[LabTrack] Database connection warning: {exc}")

    favicon_path = static_dir / "favicon.ico"

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(favicon_path, media_type="image/x-icon")

    @app.get("/health", tags=["Health"])
    async def health_check(request: Request):
        app_settings = request.app.state.settings
        return {
            "status": "healthy",
            "project": app_settings.PROJECT_NAME,
            "title": app_settings.PROJECT_TITLE,
            "environment": app_settings.ENVIRONMENT,
        }

    app.include_router(dashboard.router)
    app.include_router(auth.router)
    app.include_router(equipment.router)
    app.include_router(reagents.router)
    app.include_router(reservations.router)
    app.include_router(incidents.router)
    app.include_router(admin.router)
    return app
