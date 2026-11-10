from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from app.core.config import settings

router = APIRouter(tags=["Dashboard"])


@router.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """
    Initial landing view displaying LabTrack project details,
    welcome message, and foundation status.
    """
    templates = request.app.state.templates
    return templates.TemplateResponse(
        request=request,
        name="dashboard/index.html",
        context={
            "project_name": settings.PROJECT_NAME,
            "project_title": settings.PROJECT_TITLE,
            "faculty_name": settings.FACULTY_NAME,
            "environment": settings.ENVIRONMENT,
            "debug_mode": settings.DEBUG,
        },
    )

