from uuid import UUID

from applywell.db import job_decisions
from applywell.db.connection import Database
from applywell.schemas.job_decisions import DecisionAction, JobState


async def decide_on_job(
    account_id: UUID, posting_id: UUID, action: DecisionAction, *, database: Database
) -> JobState:
    async with database.unit_of_work() as session:
        if action == "undo":
            return await job_decisions.undo_decision(session, account_id, posting_id)
        return await job_decisions.record_decision(session, account_id, posting_id, action)
