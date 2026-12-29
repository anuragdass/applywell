from typing import Annotated, Final

from fastapi import APIRouter, Form, HTTPException, Query, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.services.applications import read_application
from applywell.services.fitted_resume import resume_file
from applywell.services.resume_choice import (
    ask_for_fitted_resume,
    read_fitted_resume,
    resume_version,
    use_fitted_resume,
    use_uploaded_resume,
)
from applywell.web.application_paths import (
    APPLICATION_PATH,
    RESUME_CHOICE_PATH,
    RESUME_FILE_PATH,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.page_news import ShownPage, page_news
from applywell.web.resume_choice_view import ResumeChoiceForm, resume_changes
from applywell.web.routes.applications import page_of, said_at
from applywell.web.routes.jobs import RequestedJob
from applywell.web.templating import templates

_AS_A_FILE: Final = {"Content-Disposition": 'attachment; filename="Resume.pdf"'}

router = APIRouter()


async def _do_as_told(job: WantedJob, form: ResumeChoiceForm, database: Database) -> bool:
    """False when the application is no longer as the person saw it."""
    match form.action:
        case "fit":
            return await ask_for_fitted_resume(job, database=database)
        case "use":
            return await use_fitted_resume(
                job, seen=form.seen, reworded=form.reworded, database=database
            )
        case "uploaded":
            return await use_uploaded_resume(job, database=database)


@router.get(f"{RESUME_CHOICE_PATH}/news")
async def show_changes_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    shown: Annotated[ShownPage, Query()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    view = await read_application(job.account_id, job_id, database=context.database)
    return page_news(request, shown, resume_version(view))


@router.get(RESUME_CHOICE_PATH)
async def show_changes(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    view = await read_fitted_resume(job, user.account.email, database=context.database)
    page = page_of(view.application, context)
    fitted = view.application.fitted
    if view.document is None or fitted is None or fitted.tailoring is None or not page.can_change:
        return RedirectResponse(APPLICATION_PATH.format(job_id=job_id), status_code=303)
    return templates.TemplateResponse(
        request,
        "application_resume.html",
        {
            "page": page,
            "news_path": f"{request.url.path}/news",
            "shown": {"seen": resume_version(view.application)},
            "changes": resume_changes(view, fitted.tailoring),
            "action": str(request.url.path),
            "file_path": RESUME_FILE_PATH.format(job_id=job_id),
        },
    )


@router.post(RESUME_CHOICE_PATH)
async def choose_resume(
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[ResumeChoiceForm, Form()],
) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    done = await _do_as_told(job, form, context.database)
    return said_at(job_id, form.action if done else "changed")


@router.get(RESUME_FILE_PATH)
async def download_resume(context: Context, user: CurrentSession, job_id: RequestedJob) -> Response:
    job = WantedJob(account_id=user.account.id, posting_id=job_id)
    view = await read_fitted_resume(job, user.account.email, database=context.database)
    if view.document is None:
        raise HTTPException(status_code=404)
    file = await resume_file(view.document)
    return Response(file.content, media_type="application/pdf", headers=_AS_A_FILE)
