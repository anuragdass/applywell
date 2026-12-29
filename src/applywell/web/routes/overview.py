from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse, Response

from applywell.db.agent_state import get_agent_state, set_paused
from applywell.db.connection import Database
from applywell.schemas.accounts import LiveSession
from applywell.schemas.agent import AgentState
from applywell.schemas.applications import WantedApplication
from applywell.services.applications import (
    ApplicationNotFoundError,
    ApplicationView,
    list_applications,
    list_with_one_read,
    read_application,
)
from applywell.services.autopilot import read_autopilot_state
from applywell.services.career_facts import count_facts
from applywell.services.profile import (
    read_job_preferences,
    read_work_eligibility_questions,
)
from applywell.services.recruiter_emails import list_emails
from applywell.services.resumes import find_resume
from applywell.web import check_wording
from applywell.web.autopilot_words import summary_of
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession, DatabaseSession
from applywell.web.home_view import (
    STEPS,
    Beside,
    NextPart,
    NextThing,
    OpenQuestion,
    activity,
    details_first,
    is_being_prepared,
    next_part,
    preferences_missing,
    resume_missing,
    waiting_in_order,
)
from applywell.web.journey import Journey
from applywell.web.routes.applications import SaidQuery, labels_of, page_of, surroundings_of
from applywell.web.routes.check import profile_link
from applywell.web.saved_words import said_at_home
from applywell.web.settings_answers import AUTOPILOT_PATH
from applywell.web.setup_steps import (
    BASICS,
    JOB_PREFERENCES,
    RESUME,
    WORK_ELIGIBILITY,
)
from applywell.web.templating import templates
from applywell.web.work_eligibility_form import MARKET_NAMES_IN_A_SENTENCE

PROFILE_LINK_PATH: Final = "/overview/profile"
NEXT_PATH: Final = "/overview/next"
ACTIVITY_PATH: Final = "/overview/activity"

router = APIRouter()


def agent_status_fragment(request: Request, context: AppContext, agent: AgentState) -> Response:
    return templates.TemplateResponse(
        request,
        "partials/agent_status.html",
        {"agent": agent, "worker": context.presence.status},
    )


class NextQuery(BaseModel):
    seen: str
    thing: str
    asked_for: UUID | None = None
    only: str = ""
    profile_version: str = ""
    suggested: str = ""
    typed: bool = False
    """Whether the person has changed anything in the question."""

    @property
    def being_answered(self) -> OpenQuestion | None:
        return OpenQuestion(self.asked_for, self.only) if self.asked_for else None


async def missing_setup(account_id: UUID, database: Database) -> list[NextThing]:
    if not await BASICS.is_complete(account_id, database):
        return [details_first(Journey.SETUP.path_of(BASICS))]
    resume = await find_resume(account_id, database=database)
    preferences = await read_job_preferences(account_id, database=database)
    return [
        *([] if resume else [resume_missing(Journey.PROFILE.path_of(RESUME))]),
        *([] if preferences else [preferences_missing(Journey.PROFILE.path_of(JOB_PREFERENCES))]),
    ]


type ApplicationsRead = tuple[tuple[WantedApplication, ...], ApplicationView | None]


async def read_waiting(
    account_id: UUID, database: Database, being_answered: OpenQuestion | None = None
) -> ApplicationsRead:
    """All, and the one that comes next."""
    return await list_with_one_read(
        account_id,
        lambda listed: next(iter(waiting_in_order(listed, being_answered)), None),
        database=database,
    )


async def _is_paused(account_id: UUID, database: Database) -> bool:
    async with database.unit_of_work() as session:
        return (await get_agent_state(session, account_id)).paused


async def read_next_part(
    account_id: UUID,
    read: ApplicationsRead,
    context: AppContext,
    being_answered: OpenQuestion | None = None,
) -> NextPart:
    applications, first = read
    setup = await missing_setup(account_id, context.database)
    emails = await list_emails(account_id, database=context.database)
    asked = page_of(first, context) if first else None
    beside = Beside(await _is_paused(account_id, context.database), being_answered)
    return next_part(setup, applications, emails.emails, asked, beside)


async def named_questions(account_id: UUID, query: SaidQuery, database: Database) -> list[str]:
    if query.job is None:
        return []
    try:
        view = await read_application(account_id, query.job, database=database)
    except ApplicationNotFoundError:
        return []
    return labels_of(view, query.question)


@router.get("/")
async def show_overview(
    request: Request,
    context: Context,
    user: CurrentSession,
    query: Annotated[SaidQuery, Query()],
) -> Response:
    account_id, database = user.account.id, context.database
    autopilot = await read_autopilot_state(account_id, database=database, settings=context.settings)
    async with database.unit_of_work() as session:
        agent = await get_agent_state(session, account_id)
    return templates.TemplateResponse(
        request,
        "overview.html",
        {
            "agent": agent,
            "worker": context.presence.status,
            "part": await read_next_part(
                account_id, await read_waiting(account_id, database), context
            ),
            "next_path": NEXT_PATH,
            "said": said_at_home(query.said, await named_questions(account_id, query, database)),
            **await profile_fields(account_id, database),
            **await activity_fields(account_id, context),
            "autopilot": summary_of(autopilot) if autopilot.can_be_set_up else None,
            "autopilot_path": AUTOPILOT_PATH,
        },
    )


@router.get(NEXT_PATH)
async def show_next_part(
    request: Request, context: Context, user: CurrentSession, shown: Annotated[NextQuery, Query()]
) -> Response:
    """Leaves a question alone that the person may be answering, unless it is not asked any more.
    While its application is prepared again, that is not known yet."""
    read = await read_waiting(user.account.id, context.database, shown.being_answered)
    if is_being_prepared(shown.asked_for, read[0]):
        return Response(status_code=204)
    part = await read_next_part(user.account.id, read, context, shown.being_answered)
    if part.version == shown.seen:
        return Response(status_code=204)
    thing = part.thing
    same_suggestion = thing is None or thing.suggestion_version == shown.suggested
    same_profile = thing is None or thing.profile_version == shown.profile_version
    same_thing = part.thing_version == shown.thing and (shown.typed or same_suggestion)
    return templates.TemplateResponse(
        request,
        "partials/home_news.html",
        {
            "part": part,
            "same_thing": same_thing,
            "outdated": same_thing and shown.typed and not (same_suggestion and same_profile),
            "same_suggestion": same_thing and not shown.typed and not same_profile,
            "new_suggestion": thing.field.suggested
            if thing and thing.field and not same_suggestion
            else "",
        },
        headers={"HX-Retarget": "#home-headline"} if same_thing else None,
    )


async def profile_fields(account_id: UUID, database: Database) -> dict[str, object]:
    link = profile_link(await count_facts(account_id, database=database), ready=True)
    questions = await read_work_eligibility_questions(account_id, database=database)
    return {
        "profile_link": link,
        "profile_link_path": PROFILE_LINK_PATH,
        "waiting_words": check_wording.waiting_sentence(link.to_check)
        if link and link.to_check
        else None,
        "skipped_path": Journey.PROFILE.path_of(WORK_ELIGIBILITY),
        "skipped_places": [
            MARKET_NAMES_IN_A_SENTENCE[market]
            for market in questions.markets
            if market in questions.skipped
        ],
    }


@router.get(PROFILE_LINK_PATH)
async def show_profile_link(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await profile_fields(user.account.id, context.database)
    return templates.TemplateResponse(request, "partials/overview_profile.html", fields)


async def activity_fields(account_id: UUID, context: AppContext) -> dict[str, object]:
    applications = await list_applications(account_id, database=context.database)
    return {
        "activity": activity(
            applications,
            surroundings_of(context),
            paused=await _is_paused(account_id, context.database),
        ),
        "activity_path": ACTIVITY_PATH,
        "steps": STEPS,
    }


@router.get(ACTIVITY_PATH)
async def show_activity(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await activity_fields(user.account.id, context)
    return templates.TemplateResponse(request, "partials/home_activity.html", fields)


@router.get("/agent/status")
async def show_agent_status(
    request: Request, context: Context, user: CurrentSession, session: DatabaseSession
) -> Response:
    agent = await get_agent_state(session, user.account.id)
    return agent_status_fragment(request, context, agent)


async def change_paused(
    request: Request,
    context: AppContext,
    user: LiveSession,
    session: DatabaseSession,
    paused: bool,
) -> Response:
    agent = await set_paused(session, user.account.id, paused)
    if "hx-request" not in request.headers:
        return RedirectResponse("/", status_code=303)
    return agent_status_fragment(request, context, agent)


@router.post("/agent/pause")
async def pause_agent(
    request: Request, context: Context, user: CurrentSession, session: DatabaseSession
) -> Response:
    return await change_paused(request, context, user, session, paused=True)


@router.post("/agent/resume")
async def resume_agent(
    request: Request, context: Context, user: CurrentSession, session: DatabaseSession
) -> Response:
    return await change_paused(request, context, user, session, paused=False)
