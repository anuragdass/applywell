from typing import Final
from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import JobDecisionRecord, JobPostingRecord
from applywell.schemas.job_decisions import Decision, JobState

# Any number will do, as long as nothing else takes the same advisory lock namespace.
JOB_DECISION_LOCKS = 4_021_002
_DECIDED: Final[dict[str, JobState]] = {"apply": "will_apply", "skip": "skipped"}


class JobNotFoundError(Exception):
    def __init__(self) -> None:
        super().__init__("there is no such job")


def counting_decision_of(account_id: UUID) -> ColumnElement[bool]:
    return and_(
        JobDecisionRecord.account_id == account_id,
        JobDecisionRecord.posting_id == JobPostingRecord.id,
        or_(
            JobDecisionRecord.decision == "skip",
            JobPostingRecord.reopened_at.is_(None),
            JobDecisionRecord.decided_at > JobPostingRecord.reopened_at,
        ),
    )


async def record_decision(
    session: AsyncSession, account_id: UUID, posting_id: UUID, decision: Decision
) -> JobState:
    await _take_turn(session, account_id, posting_id)
    state = await read_job_state(session, account_id, posting_id)
    if state == "closed" and decision == "apply":
        return state
    statement = insert(JobDecisionRecord).values(
        account_id=account_id,
        posting_id=posting_id,
        decision=decision,
        decided_at=func.clock_timestamp(),
    )
    stored_one_counts = (
        exists()
        .where(JobPostingRecord.id == posting_id, counting_decision_of(account_id))
        .correlate(JobDecisionRecord)
    )
    async with session.begin_nested() as write:
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[JobDecisionRecord.account_id, JobDecisionRecord.posting_id],
                set_={
                    "decision": statement.excluded.decision,
                    "decided_at": statement.excluded.decided_at,
                },
                where=or_(
                    JobDecisionRecord.decision != statement.excluded.decision,
                    ~stored_one_counts,
                ),
            )
        )
        state = await read_job_state(session, account_id, posting_id)
        if state == "closed" and decision == "apply":
            await write.rollback()
    return state


async def undo_decision(session: AsyncSession, account_id: UUID, posting_id: UUID) -> JobState:
    await _take_turn(session, account_id, posting_id)
    await session.execute(
        delete(JobDecisionRecord).where(
            JobDecisionRecord.account_id == account_id,
            JobDecisionRecord.posting_id == posting_id,
        )
    )
    return await read_job_state(session, account_id, posting_id)


async def _take_turn(session: AsyncSession, account_id: UUID, posting_id: UUID) -> None:
    # Lock order: account, this pair's turn, decision row; the posting only gets a key share.
    await require_account(session, account_id)
    pair = func.hashtext(f"{account_id}:{posting_id}")
    await session.execute(select(func.pg_advisory_xact_lock(JOB_DECISION_LOCKS, pair)))


async def read_job_state(session: AsyncSession, account_id: UUID, posting_id: UUID) -> JobState:
    result = await session.execute(
        select(JobPostingRecord.closed_at, JobDecisionRecord.decision)
        .outerjoin(JobDecisionRecord, counting_decision_of(account_id))
        .where(JobPostingRecord.id == posting_id)
    )
    row = result.one_or_none()
    if row is None:
        raise JobNotFoundError
    closed_at, decision = row
    if closed_at is not None:
        return "closed"
    return "undecided" if decision is None else _DECIDED[decision]
