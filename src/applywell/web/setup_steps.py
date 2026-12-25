from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from applywell.db.connection import Database
from applywell.services.profile import find_missing_basics, find_work_eligibility_to_ask

SETUP_PATH = "/setup"


@dataclass(frozen=True)
class SetupStep:
    key: str
    title: str
    template: str
    is_complete: Callable[[UUID, Database], Awaitable[bool]]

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


BASICS = SetupStep(
    key="basics", title="Basics", template="setup_basics.html", is_complete=_has_basics
)
WORK_ELIGIBILITY = SetupStep(
    key="work-eligibility",
    title="Work permission",
    template="setup_work_eligibility.html",
    is_complete=_has_nothing_to_ask_about_work,
)
SETUP_STEPS = (BASICS, WORK_ELIGIBILITY)


async def next_step(account_id: UUID, database: Database) -> SetupStep | None:
    for step in SETUP_STEPS:
        if not await step.is_complete(account_id, database):
            return step
    return None
