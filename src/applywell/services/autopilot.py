"""Sending applications without asking first, once a person has seen enough of them go out."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db import autopilot
from applywell.db.connection import Database
from applywell.schemas.autopilot import AutopilotRules, AutopilotState


class AutopilotNotEarnedError(Exception):
    def __init__(self) -> None:
        super().__init__("too few applications were approved by hand and sent")


async def read_autopilot_state(
    account_id: UUID, *, database: Database, settings: Settings
) -> AutopilotState:
    async with database.unit_of_work() as session:
        return await _state(session, account_id, settings)


async def turn_on_autopilot(
    account_id: UUID, rules: AutopilotRules, *, database: Database, settings: Settings
) -> None:
    """Also changes the rules while it is on."""
    async with database.unit_of_work() as session:
        if not (await _state(session, account_id, settings)).can_be_set_up:
            raise AutopilotNotEarnedError
        await autopilot.turn_on(session, account_id, rules)


async def turn_off_autopilot(account_id: UUID, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await autopilot.turn_off(session, account_id)


async def _state(session: AsyncSession, account_id: UUID, settings: Settings) -> AutopilotState:
    return AutopilotState(
        autopilot=await autopilot.read_autopilot(session, account_id),
        approved=await autopilot.count_sent_with_approval(session, account_id),
        needed=settings.autopilot_after_applications,
    )
