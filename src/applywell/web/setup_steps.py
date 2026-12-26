from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from applywell import PRODUCT_NAME
from applywell.db.connection import Database
from applywell.services.profile import (
    find_missing_basics,
    find_work_eligibility_to_ask,
    should_ask_for_job_preferences,
)
from applywell.services.resumes import has_resume_or_skipped_it

SETUP_PATH = "/setup"


@dataclass(frozen=True)
class SetupStep:
    key: str
    title: str
    template: str
    is_complete: Callable[[UUID, Database], Awaitable[bool]]
    holds_setup_open: bool = True
    skip_note: str = ""

    @property
    def path(self) -> str:
        return f"{SETUP_PATH}/{self.key}"

    @property
    def skip_path(self) -> str:
        return f"{self.path}/skip"


async def _has_basics(account_id: UUID, database: Database) -> bool:
    return not (await find_missing_basics(account_id, database=database)).missing


async def _has_nothing_to_ask_about_work(account_id: UUID, database: Database) -> bool:
    return not (await find_work_eligibility_to_ask(account_id, database=database)).markets


async def _has_dealt_with_the_resume(account_id: UUID, database: Database) -> bool:
    return await has_resume_or_skipped_it(account_id, database=database)


async def _has_dealt_with_job_preferences(account_id: UUID, database: Database) -> bool:
    return not await should_ask_for_job_preferences(account_id, database=database)


BASICS = SetupStep(
    key="basics", title="Basics", template="setup_basics.html", is_complete=_has_basics
)
RESUME = SetupStep(
    key="resume",
    title="Resume",
    template="setup_resume.html",
    is_complete=_has_dealt_with_the_resume,
    holds_setup_open=False,
    skip_note=f"{PRODUCT_NAME} needs your resume before it can apply to a job that asks for one.",
)
WORK_ELIGIBILITY = SetupStep(
    key="work-eligibility",
    title="Work permission",
    template="setup_work_eligibility.html",
    is_complete=_has_nothing_to_ask_about_work,
    skip_note=(
        f"Skipping saves nothing from this page. {PRODUCT_NAME} needs your answer before it can "
        "apply to a job that asks."
    ),
)
JOB_PREFERENCES = SetupStep(
    key="job-preferences",
    title="Job preferences",
    template="setup_job_preferences.html",
    is_complete=_has_dealt_with_job_preferences,
    skip_note=(
        f"Skipping saves nothing from this page. {PRODUCT_NAME} needs to know the roles you want "
        "before it can look for jobs for you."
    ),
)
SETUP_STEPS = (BASICS, RESUME, WORK_ELIGIBILITY, JOB_PREFERENCES)


async def next_step(account_id: UUID, database: Database) -> SetupStep | None:
    # A step that does not hold setup open is offered only on the way to a later one that does,
    # so an account that finished setup before such a step existed is not led back into it.
    on_the_way = None
    for step in SETUP_STEPS:
        if await step.is_complete(account_id, database):
            continue
        if step.holds_setup_open:
            return on_the_way or step
        on_the_way = on_the_way or step
    return None
