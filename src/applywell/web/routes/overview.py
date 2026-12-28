from typing import Final
from uuid import UUID

from fastapi import APIRouter, Request
from starlette.responses import RedirectResponse, Response

from applywell.db.agent_state import get_agent_state, set_paused
from applywell.db.connection import Database
from applywell.schemas.accounts import LiveSession
from applywell.schemas.agent import AgentState
from applywell.services.applications import list_applications
from applywell.services.autopilot import read_autopilot_state
from applywell.services.career_facts import count_facts
from applywell.services.profile import (
    read_job_preferences,
    read_work_eligibility_questions,
)
from applywell.services.recruiter_emails import list_emails
from applywell.services.resumes import find_resume
from applywell.services.waiting_alerts import EMAILS_PATH
from applywell.web import check_wording
from applywell.web.application_standing import waiting_for_the_person
from applywell.web.application_view import grouped
from applywell.web.autopilot_words import summary_of
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession, DatabaseSession
from applywell.web.email_list_view import waiting_emails
from applywell.web.journey import Journey
from applywell.web.routes.applications import surroundings_of
from applywell.web.routes.check import profile_link
from applywell.web.settings_page import AUTOPILOT_PATH
from applywell.web.setup_steps import (
    BASICS,
    JOB_PREFERENCES,
    RESUME,
    WORK_ELIGIBILITY,
)
from applywell.web.templating import templates
from applywell.web.work_eligibility_form import MARKET_NAMES_IN_A_SENTENCE

PROFILE_LINK_PATH: Final = "/overview/profile"
APPLICATIONS_SUMMARY_PATH: Final = "/overview/applications"

router = APIRouter()


def agent_status_fragment(request: Request, context: AppContext, agent: AgentState) -> Response:
    return templates.TemplateResponse(
        request,
        "partials/agent_status.html",
        {"agent": agent, "worker": context.presence.status},
    )


@router.get("/")
async def show_overview(request: Request, context: Context, user: CurrentSession) -> Response:
    basics_done = await BASICS.is_complete(user.account.id, context.database)
    questions = await read_work_eligibility_questions(user.account.id, database=context.database)
    resume = await find_resume(user.account.id, database=context.database)
    preferences = await read_job_preferences(user.account.id, database=context.database)
    autopilot = await read_autopilot_state(
        user.account.id, database=context.database, settings=context.settings
    )
    async with context.database.unit_of_work() as session:
        agent = await get_agent_state(session, user.account.id)
    return templates.TemplateResponse(
        request,
        "overview.html",
        {
            "agent": agent,
            "worker": context.presence.status,
            "unfinished_path": None if basics_done else Journey.SETUP.path_of(BASICS),
            "missing_resume_path": (
                Journey.PROFILE.path_of(RESUME) if basics_done and resume is None else None
            ),
            "missing_preferences_path": (
                Journey.PROFILE.path_of(JOB_PREFERENCES)
                if basics_done and preferences is None
                else None
            ),
            **await profile_fields(user.account.id, context.database),
            **await application_fields(user.account.id, context),
            "autopilot": summary_of(autopilot) if autopilot.can_be_set_up else None,
            "autopilot_path": AUTOPILOT_PATH,
            "skipped_path": Journey.PROFILE.path_of(WORK_ELIGIBILITY),
            "skipped_places": [
                MARKET_NAMES_IN_A_SENTENCE[market]
                for market in questions.markets
                if market in questions.skipped
            ],
        },
    )


async def profile_fields(account_id: UUID, database: Database) -> dict[str, object]:
    link = profile_link(await count_facts(account_id, database=database), ready=True)
    return {
        "profile_link": link,
        "profile_link_path": PROFILE_LINK_PATH,
        "waiting_words": check_wording.waiting_sentence(link.to_check)
        if link and link.to_check
        else None,
    }


@router.get(PROFILE_LINK_PATH)
async def show_profile_link(request: Request, context: Context, user: CurrentSession) -> Response:
    fields = await profile_fields(user.account.id, context.database)
    return templates.TemplateResponse(request, "partials/overview_profile.html", fields)


async def application_fields(account_id: UUID, context: AppContext) -> dict[str, object]:
    applications = await list_applications(account_id, database=context.database)
    emails = await list_emails(account_id, database=context.database)
    return {
        "emails_waiting": waiting_emails(emails.emails),
        "emails_path": EMAILS_PATH,
        "application_groups": grouped(applications, surroundings_of(context)),
        "applications_waiting": waiting_for_the_person(applications),
        "applications_path": APPLICATIONS_SUMMARY_PATH,
    }


@router.get(APPLICATIONS_SUMMARY_PATH)
async def show_applications_summary(
    request: Request, context: Context, user: CurrentSession
) -> Response:
    fields = await application_fields(user.account.id, context)
    return templates.TemplateResponse(request, "partials/overview_applications.html", fields)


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
