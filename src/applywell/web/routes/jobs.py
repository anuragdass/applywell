from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Final
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.agent_state import get_agent_state
from applywell.schemas.accounts import LiveSession
from applywell.schemas.job_decisions import DecisionForm, JobState
from applywell.schemas.open_jobs import AccountJob, JobView, OpenJobsPage, ShownJob
from applywell.services.job_decisions import decide_on_job
from applywell.services.open_jobs import (
    InvalidCursorError,
    read_job,
    read_list_news,
    read_open_jobs,
)
from applywell.web.context import AppContext
from applywell.web.days import ShownDay
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.errors import error_response
from applywell.web.job_cards import (
    BEST_JOBS,
    NEWEST_JOBS,
    OPEN_JOBS,
    UNFIT_JOBS,
    JobCard,
    JobList,
    ListWords,
    OtherPlace,
)
from applywell.web.job_news import PROFILE_CHANGED, ShownList, news_sentence, shown_list
from applywell.web.job_paths import (
    COMPANIES_PATH,
    JOB_NEWS_PATH,
    JOBS_PATH,
    decision_path,
    job_path,
)
from applywell.web.job_reasons import reasons_against, reasons_for
from applywell.web.journey import SETUP_PATH, Journey
from applywell.web.page_news import ShownPage, page_news
from applywell.web.reading_words import reads_postings, unread_sentence
from applywell.web.reason import listed
from applywell.web.setup_steps import JOB_PREFERENCES
from applywell.web.skills_view import SKILLS_PATH
from applywell.web.templating import templates

_SHOW: Final[dict[JobView, str | None]] = {"matching": None, "unfit": "more", "all": "all"}
_VIEW: Final = {show: view for view, show in _SHOW.items()}

router = APIRouter()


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
        published=ShownDay.seen_from(now, published) if published else None,
        url=job.url,
        reasons_for=reasons_for(shown.fit),
        reasons_against=reasons_against(shown.fit),
        state=state,
        by_hand_only=job.by_hand_only,
        decision_path=decision_path(job.id),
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
    show = _SHOW[view]
    query = {} if show is None else {"show": show}
    if cursor is not None:
        query["cursor"] = cursor
    return f"{JOBS_PATH}?{urlencode(query)}" if query else JOBS_PATH


def _words_of(page: OpenJobsPage) -> ListWords:
    match page.view:
        case "matching":
            return BEST_JOBS if page.by_skills else NEWEST_JOBS
        case "unfit":
            return UNFIT_JOBS
        case "all":
            return OPEN_JOBS


async def _unread_words(
    context: AppContext, user: LiveSession, shown: Sequence[ShownJob | AccountJob]
) -> str | None:
    async with context.database.unit_of_work() as session:
        agent = await get_agent_state(session, user.account.id)
    return unread_sentence(
        unread=sum(job.fit.requirements is None for job in shown),
        shown=len(shown),
        paused=agent.paused,
        reads=reads_postings(context.settings),
    )


@router.get(JOBS_PATH)
async def show_jobs(
    request: Request,
    context: Context,
    user: CurrentSession,
    cursor: str | None = None,
    show: str | None = None,
) -> Response:
    view = _VIEW.get(show)
    if view is None:
        return RedirectResponse(JOBS_PATH, status_code=303)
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
        words=_words_of(page),
    )
    return templates.TemplateResponse(
        request,
        "jobs.html",
        {
            "list": jobs,
            "page": page,
            "news_path": _news_path(shown_list(page)),
            "preferences_path": Journey.PROFILE.path_of(JOB_PREFERENCES),
            "matching_path": list_path("matching"),
            "unfit_path": list_path("unfit"),
            "all_jobs_path": list_path("all"),
            "skills_path": SKILLS_PATH,
            "companies_path": COMPANIES_PATH,
            "unread_words": await _unread_words(context, user, page.jobs),
            "unknown_cities_words": listed([f"“{city}”" for city in page.unknown_cities], "or")
            if page.unknown_cities
            else None,
        },
    )


def _news_path(shown: ShownList) -> str:
    known = shown.model_dump(mode="json", exclude_none=True, exclude={"told"})
    return f"{JOB_NEWS_PATH}?{urlencode(known)}"


@router.get(JOB_NEWS_PATH)
async def show_news(
    request: Request, context: Context, user: CurrentSession, shown: Annotated[ShownList, Query()]
) -> Response:
    news = await read_list_news(
        user.account.id,
        view=shown.view,
        since=shown.moment,
        today=datetime.now(UTC).date(),
        database=context.database,
    )
    words = news_sentence(news, shown)
    if (words or "") == shown.told:
        return Response(status_code=204)
    same_list = words == PROFILE_CHANGED
    return templates.TemplateResponse(
        request,
        "partials/job_news.html",
        {
            "words": words,
            "link_words": "Show it now" if same_list else "Show the new jobs",
            "list_path": list_path(shown.page if same_list else shown.view),
        },
    )


@router.get(JOBS_PATH + "/{job_id}")
async def show_job(
    request: Request, context: Context, user: CurrentSession, job_id: RequestedJob
) -> Response:
    now = datetime.now(UTC)
    found = await read_job(user.account.id, job_id, today=now.date(), database=context.database)
    card = job_card(found, found.state, now)
    return templates.TemplateResponse(
        request,
        "job.html",
        {
            "card": card,
            "news_path": f"{job_path(job_id)}/news",
            "shown": {"seen": card.reasons_version},
            "unread_words": await _unread_words(context, user, (found,)),
        },
    )


@router.get(JOBS_PATH + "/{job_id}/news")
async def show_job_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    job_id: RequestedJob,
    shown: Annotated[ShownPage, Query()],
) -> Response:
    now = datetime.now(UTC)
    found = await read_job(user.account.id, job_id, today=now.date(), database=context.database)
    return page_news(request, shown, job_card(found, found.state, now).reasons_version)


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
    now = datetime.now(UTC)
    found = await read_job(user.account.id, job_id, today=now.date(), database=context.database)
    card = job_card(found, found.state, now)
    return templates.TemplateResponse(
        request, "partials/job_card.html", {"card": card, "level": 1 if form.alone else 3}
    )
