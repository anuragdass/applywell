from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Form, Query, Request
from pydantic import Field
from starlette.responses import RedirectResponse, Response

from applywell.db.agent_state import get_agent_state
from applywell.db.connection import Database
from applywell.db.profile_facts import FactNotFoundError
from applywell.schemas.profile_text import NAME_MAX_LENGTH
from applywell.schemas.skill_demand import PlannedSkill, SkillDemand, SkillPlanForm
from applywell.services.profile import ProfileFullError, read_confirmed_facts
from applywell.services.skill_demand import read_skill_demand
from applywell.services.skill_plans import forget_plan, plan_skill
from applywell.services.used_skills import JobFullError, add_used_skill
from applywell.web.check_wording import full_sentence
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.errors import ErrorPage, error_response
from applywell.web.hidden_characters import clean_text
from applywell.web.job_paths import JOBS_PATH
from applywell.web.page_news import ShownPage, page_news
from applywell.web.reading_words import reads_postings, what_comes
from applywell.web.skills_view import (
    ADD_SKILL_PATH,
    SKILLS_PATH,
    card_after,
    skills_page,
    skills_seen,
)
from applywell.web.templating import templates
from applywell.web.used_skill_form import (
    JOB_IS_FULL,
    JOB_IS_GONE,
    UsedSkillFields,
    UsedSkillForm,
    jobs_to_choose,
    read_used_skill,
)

PLAN_PATH: Final = f"{SKILLS_PATH}/plan"
NEWS_PATH: Final = f"{SKILLS_PATH}/news"
ADDED: Final = (
    "The skill is in your profile. Your resume file stays as it is, so add it there too when "
    "you next change it."
)
LISTS_FULL: Final = ErrorPage(
    "Your lists are full", "Take a skill off one of them before you add another."
)

router = APIRouter()


class ShownSkills(ShownPage):
    covered: int = Field(ge=0)


async def handle_too_many_plans(request: Request, _: Exception) -> Response:
    return error_response(request, 409, LISTS_FULL)


async def _demand_of(account_id: UUID, context: AppContext) -> SkillDemand:
    return await read_skill_demand(
        account_id,
        today=datetime.now(UTC).date(),
        database=context.database,
        settings=context.settings,
    )


@router.get(SKILLS_PATH)
async def show_skills(
    request: Request, context: Context, user: CurrentSession, added: bool = False
) -> Response:
    page = skills_page(await _demand_of(user.account.id, context))
    async with context.database.unit_of_work() as session:
        agent = await get_agent_state(session, user.account.id)
    return templates.TemplateResponse(
        request,
        "skills.html",
        {
            "page": page,
            "shown": {"seen": page.seen, "covered": page.covered},
            "plan_path": PLAN_PATH,
            "jobs_path": JOBS_PATH,
            "news_path": NEWS_PATH,
            "said": ADDED if added else None,
            "what_comes": what_comes(agent.paused, reads_postings(context.settings)),
        },
    )


@router.get(NEWS_PATH)
async def show_skills_news(
    request: Request,
    context: Context,
    user: CurrentSession,
    shown: Annotated[ShownSkills, Query()],
) -> Response:
    demand = await _demand_of(user.account.id, context)
    return page_news(request, shown, skills_seen(demand, shown.covered))


@router.post(PLAN_PATH)
async def decide_on_skill(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[SkillPlanForm, Form()],
) -> Response:
    account_id, database = user.account.id, context.database
    if form.plan == "undecided":
        await forget_plan(account_id, form.name, database=database)
        # Which plan it was makes no difference to a card that is no longer planned.
        skill = PlannedSkill(name=form.name, kind=form.kind, plan="learn")
    else:
        skill = PlannedSkill(name=form.name, kind=form.kind, plan=form.plan)
        await plan_skill(account_id, skill, database=database)
    if "hx-request" not in request.headers:
        return RedirectResponse(SKILLS_PATH, status_code=303)
    card = card_after(await _demand_of(account_id, context), skill)
    return templates.TemplateResponse(
        request, "partials/skill_card.html", {"card": card, "plan_path": PLAN_PATH}
    )


async def _jobs_of(account_id: UUID, database: Database) -> dict[str, str]:
    return jobs_to_choose(await read_confirmed_facts(account_id, database=database))


def _form_page(request: Request, fields: UsedSkillFields) -> Response:
    return templates.TemplateResponse(
        request,
        "skill_form.html",
        {"fields": fields, "action": ADD_SKILL_PATH, "back_path": SKILLS_PATH},
        status_code=422 if fields.errors else 200,
    )


def _refused(
    request: Request, form: UsedSkillForm, jobs: Mapping[str, str], field: str, words: str
) -> Response:
    return _form_page(request, UsedSkillFields(form, jobs, {field: (words,)}))


@router.get(ADD_SKILL_PATH)
async def show_skill_form(
    request: Request,
    context: Context,
    user: CurrentSession,
    name: Annotated[str, Query(max_length=NAME_MAX_LENGTH)] = "",
) -> Response:
    """`name` is what jobs ask for: it is only filled in, for the person to save or not."""
    jobs = await _jobs_of(user.account.id, context.database)
    return _form_page(request, UsedSkillFields(UsedSkillForm(name=clean_text(name)), jobs))


@router.post(ADD_SKILL_PATH)
async def save_used_skill(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[UsedSkillForm, Form()],
) -> Response:
    account_id, database = user.account.id, context.database
    jobs = await _jobs_of(account_id, database)
    used = read_used_skill(form, jobs)
    if isinstance(used, UsedSkillFields):
        return _form_page(request, used)
    try:
        await add_used_skill(account_id, used.skill, used.use, database=database)
    except ProfileFullError as full:
        words = full_sentence(used.skill.kind, full.at_most, full.held)
        return _refused(request, form, jobs, "name", words)
    except JobFullError:
        return _refused(request, form, jobs, "did", JOB_IS_FULL)
    except FactNotFoundError:
        return _refused(request, form, await _jobs_of(account_id, database), "job", JOB_IS_GONE)
    return RedirectResponse(f"{SKILLS_PATH}?added=true", status_code=303)
