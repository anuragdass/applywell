from datetime import UTC, datetime

from fastapi import APIRouter, Request
from starlette.responses import Response

from applywell.services.insights import read_insights
from applywell.web.application_paths import APPLICATIONS_PATH, INSIGHTS_PATH
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.insights_view import insights_page
from applywell.web.job_paths import JOBS_PATH
from applywell.web.skills_view import SKILLS_PATH
from applywell.web.templating import templates

router = APIRouter()


@router.get(INSIGHTS_PATH)
async def show_insights(request: Request, context: Context, user: CurrentSession) -> Response:
    today = datetime.now(UTC).date()
    insights = await read_insights(
        user.account.id, today=today, database=context.database, settings=context.settings
    )
    return templates.TemplateResponse(
        request,
        "insights.html",
        {
            "page": insights_page(insights, today),
            "applications_path": APPLICATIONS_PATH,
            "jobs_path": JOBS_PATH,
            "skills_path": SKILLS_PATH,
        },
    )
