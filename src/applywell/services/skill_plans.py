"""What a person decides about a skill that jobs ask for and the profile does not show."""

from typing import Final
from uuid import UUID

from applywell.db import skill_plans
from applywell.db.accounts import require_account
from applywell.db.connection import Database
from applywell.schemas.skill_demand import PlannedSkill

# Every one is compared with the profile each time the page is opened.
PLANS_MAX: Final = 200


class TooManyPlansError(Exception):
    def __init__(self) -> None:
        super().__init__("the account has planned something for as many skills as it can")


async def plan_skill(account_id: UUID, skill: PlannedSkill, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        if await skill_plans.count_other_skill_plans(session, account_id, skill.name) >= PLANS_MAX:
            raise TooManyPlansError
        await skill_plans.keep_skill_plan(session, account_id, skill)


async def forget_plan(account_id: UUID, name: str, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await skill_plans.forget_skill_plan(session, account_id, name)
