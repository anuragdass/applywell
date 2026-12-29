from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from fastapi import APIRouter, Request
from starlette.responses import Response

from applywell.db.connection import Database
from applywell.services.applications import list_answers_for_all_jobs
from applywell.services.career_facts import count_facts
from applywell.services.profile import read_confirmed_facts, read_work_eligibility_questions
from applywell.services.resumes import find_resume
from applywell.web.career_page import CHECK_PATH
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.journey import PROFILE_PATH
from applywell.web.profile_view import (
    ProfilePart,
    given_answers_parts,
    profile_parts,
    skills_worth_having,
)
from applywell.web.setup_steps import BASICS, JOB_PREFERENCES, RESUME, WORK_ELIGIBILITY
from applywell.web.skills_view import SKILLS_PATH
from applywell.web.templating import templates

PARTS_PATH: Final = f"{PROFILE_PATH}/parts"
SAVED_WORDS: Final = {
    BASICS.key: "Your details are saved.",
    RESUME.key: "Your resume is saved.",
    WORK_ELIGIBILITY.key: "Your work permission is saved.",
    JOB_PREFERENCES.key: "The jobs you want are saved.",
}

router = APIRouter()


async def read_parts(account_id: UUID, database: Database) -> tuple[ProfilePart, ...]:
    parts = profile_parts(
        await read_confirmed_facts(account_id, database=database),
        await find_resume(account_id, database=database),
        await read_work_eligibility_questions(account_id, database=database),
        await count_facts(account_id, database=database),
        CHECK_PATH,
    )
    given = await list_answers_for_all_jobs(
        account_id, today=datetime.now(UTC).date(), database=database
    )
    return (*parts, skills_worth_having(SKILLS_PATH), *given_answers_parts(given))


@router.get(PROFILE_PATH)
async def show_profile(
    request: Request, context: Context, user: CurrentSession, saved: str | None = None
) -> Response:
    return templates.TemplateResponse(
        request,
        "profile.html",
        {
            "parts": await read_parts(user.account.id, context.database),
            "parts_path": PARTS_PATH,
            "saved_words": SAVED_WORDS.get(saved) if saved else None,
        },
    )


@router.get(PARTS_PATH)
async def show_profile_parts(request: Request, context: Context, user: CurrentSession) -> Response:
    parts = await read_parts(user.account.id, context.database)
    return templates.TemplateResponse(request, "partials/profile_parts.html", {"parts": parts})
