from typing import Final

from fastapi import APIRouter, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.services.interviews import prepare_for_interview, read_interview
from applywell.web.application_paths import APPLICATION_PATH, INTERVIEW_PATH
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.interview_view import interview_page
from applywell.web.leading import lead_to
from applywell.web.routes.jobs import RequestedJob
from applywell.web.templating import templates

BODY_PATH: Final = f"{INTERVIEW_PATH}/questions"

router = APIRouter()


async def _shown(request: Request, job: WantedJob, template: str, database: Database) -> Response:
    page = interview_page(await read_interview(job, database=database))
    if page is None:
        return lead_to(request, APPLICATION_PATH.format(job_id=job.posting_id))
    return templates.TemplateResponse(
        request,
        template,
        {
            "page": page,
            "action": INTERVIEW_PATH.format(job_id=job.posting_id),
            "body_path": BODY_PATH.format(job_id=job.posting_id),
        },
    )


@router.get(INTERVIEW_PATH)
async def show_interview(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    return await _shown(request, job, "interview.html", context.database)


@router.get(BODY_PATH)
async def show_questions(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    return await _shown(request, job, "partials/interview_questions.html", context.database)


@router.post(INTERVIEW_PATH)
async def prepare(context: Context, user: CurrentSession, job_id: RequestedJob) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    await prepare_for_interview(job, database=context.database)
    return RedirectResponse(INTERVIEW_PATH.format(job_id=job_id), status_code=303)
