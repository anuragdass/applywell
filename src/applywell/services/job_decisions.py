from uuid import UUID

from applywell.db import job_decisions
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.job_decisions import DecisionAction, JobState


async def decide_on_job(
    account_id: UUID, posting_id: UUID, action: DecisionAction, *, database: Database
) -> JobState:
    async with database.unit_of_work() as session:
        if action == "undo":
            state = await job_decisions.undo_decision(session, account_id, posting_id)
        else:
            state = await job_decisions.record_decision(session, account_id, posting_id, action)
        await publish_event(session, account_id, ApplicationsChanged())
        return state
