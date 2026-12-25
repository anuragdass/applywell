from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from applywell.db.connection import Database
from applywell.services.profile import find_missing_basics

SETUP_PATH = "/setup"


@dataclass(frozen=True)
class SetupStep:
    key: str
    title: str
    is_complete: Callable[[UUID, Database], Awaitable[bool]]

    @property
    def path(self) -> str:
        return f"{SETUP_PATH}/{self.key}"


async def _has_basics(account_id: UUID, database: Database) -> bool:
    return not (await find_missing_basics(account_id, database=database)).missing


BASICS = SetupStep(key="basics", title="Basics", is_complete=_has_basics)
SETUP_STEPS = (BASICS,)


async def next_step(account_id: UUID, database: Database) -> SetupStep | None:
    for step in SETUP_STEPS:
        if not await step.is_complete(account_id, database):
            return step
    return None
