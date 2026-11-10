from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.core.config import settings, BASE_DIR
from app.core.database import engine
import app.models  # noqa: F401 - Register models with SQLAlchemy metadata
from app.routers import dashboard

# Initialize FastAPI application
app = FastAPI(
    title=settings.PROJECT_NAME,
    description=settings.PROJECT_TITLE,
    version="0.1.0",
    debug=settings.DEBUG,
)

# Template and static paths
TEMPLATES_DIR = BASE_DIR / "app" / "templates"
STATIC_DIR = BASE_DIR / "app" / "static"

# Ensure directories exist
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

# Mount static files
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# Configure Jinja2 templates and attach to app state
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
app.state.templates = templates


@app.on_event("startup")
async def startup_event():
    """
    Verify database engine connectivity on application startup.
    """
    try:
        with engine.connect() as conn:
            pass
        print(f"[LabTrack] Database connection verified ({settings.DATABASE_URL}).")
    except Exception as exc:
        print(f"[LabTrack] Database connection warning: {exc}")


@app.get("/health", tags=["Health"])
async def health_check():
    """
    Lightweight health check endpoint for monitoring application status.
    """
    return {
        "status": "healthy",
        "project": settings.PROJECT_NAME,
        "title": settings.PROJECT_TITLE,
        "environment": settings.ENVIRONMENT,
    }


# Register routers
app.include_router(dashboard.router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )

