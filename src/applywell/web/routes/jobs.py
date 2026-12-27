from datetime import UTC, datetime
from typing import Annotated, Final
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from starlette.responses import RedirectResponse, Response

from applywell.schemas.job_decisions import DecisionForm, JobState
from applywell.schemas.open_jobs import AccountJob, JobView, ShownJob
from applywell.services.job_decisions import decide_on_job
from applywell.services.open_jobs import InvalidCursorError, read_job, read_open_jobs
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.errors import error_response
from applywell.web.job_cards import JobCard, JobList, OtherPlace, PublishedDay
from applywell.web.job_reasons import reasons_against, reasons_for
from applywell.web.journey import SETUP_PATH, Journey
from applywell.web.setup_steps import JOB_PREFERENCES
from applywell.web.templating import templates

JOBS_PATH: Final = "/jobs"
ALL_JOBS: Final = "all"

router = APIRouter()


def job_path(job_id: UUID) -> str:
    return f"{JOBS_PATH}/{job_id}"


def job_card(shown: ShownJob | AccountJob, state: JobState, now: datetime) -> JobCard:
    job, published = shown.job, shown.job.published_at
    return JobCard(
        id=job.id,
        title=job.title,
        company=job.company,
        places=job.places,
        other_places=tuple(
            OtherPlace(places=copy.places, path=job_path(copy.posting_id), chosen=copy.chosen)
            for copy in shown.other_places
        ),
        place_unclear=job.place_unclear,
        workplace=job.workplace,
        published=PublishedDay.seen_from(now, published) if published else None,
        url=job.url,
        reasons_for=reasons_for(shown.fit),
        reasons_against=reasons_against(shown.fit),
        state=state,
        decision_path=f"{job_path(job.id)}/decision",
    )


def requested_job(job_id: str) -> UUID:
    try:
        return UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=404) from None


RequestedJob = Annotated[UUID, Depends(requested_job)]


async def handle_missing_job(request: Request, _: Exception) -> Response:
    return error_response(request, 404)


async def handle_no_markets(request: Request, _: Exception) -> Response:
    if "hx-request" in request.headers:
        return Response(status_code=204, headers={"HX-Redirect": SETUP_PATH})
    return RedirectResponse(SETUP_PATH, status_code=303)


def list_path(view: JobView, cursor: str | None = None) -> str:
    query = {"show": ALL_JOBS} if view == "all" else {}
    if cursor is not None:
        query["cursor"] = cursor
    return f"{JOBS_PATH}?{urlencode(query)}" if query else JOBS_PATH


@router.get(JOBS_PATH)
async def show_jobs(
    request: Request,
    context: Context,
    user: CurrentSession,
    cursor: str | None = None,
    show: str | None = None,
) -> Response:
    if show not in (None, ALL_JOBS):
        return RedirectResponse(JOBS_PATH, status_code=303)
    view: JobView = "matching" if show is None else "all"
    now = datetime.now(UTC)
    try:
        page = await read_open_jobs(
            user.account.id,
            view=view,
            cursor=cursor,
            today=now.date(),
            database=context.database,
        )
    except InvalidCursorError:
        return RedirectResponse(list_path(view), status_code=303)
    older = page.next_cursor
    jobs = JobList(
        jobs=tuple(job_card(shown, "undecided", now) for shown in page.jobs),
        total=page.total,
        older_path=list_path(view, older) if older else None,
        newest_path=None if cursor is None else list_path(view),
        best_first=page.view == "matching" and page.by_skills,
    )
    return templates.TemplateResponse(
        request,
        "jobs.html",
        {
            "list": jobs,
            "page": page,
            "preferences_path": Journey.PROFILE.path_of(JOB_PREFERENCES),
            "matching_path": list_path("matching"),
            "all_jobs_path": list_path("all"),
        },
    )


async def _card_of(context: Context, user: CurrentSession, job_id: UUID) -> JobCard:
    now = datetime.now(UTC)
    found = await read_job(user.account.id, job_id, today=now.date(), database=context.database)
    return job_card(found, found.state, now)


@router.get(JOBS_PATH + "/{job_id}")
async def show_job(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    card = await _card_of(context, user, job_id)
    return templates.TemplateResponse(request, "job.html", {"card": card})


@router.post(JOBS_PATH + "/{job_id}/decision")
async def decide(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    form: Annotated[DecisionForm, Form()],
) -> Response:
    await decide_on_job(user.account.id, job_id, form.decision, database=context.database)
    if "hx-request" not in request.headers:
        return RedirectResponse(job_path(job_id), status_code=303)
    card = await _card_of(context, user, job_id)
    return templates.TemplateResponse(request, "partials/job_card.html", {"card": card})
