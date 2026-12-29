from typing import Final
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import (
    AgentStateRecord,
    ApplicationRecord,
    JobDecisionRecord,
    JobPostingRecord,
    SubmissionRecord,
)
from applywell.db.submission_guard import has_applied, lock_applications, withdraw_unsent
from applywell.schemas.job_decisions import Decision, JobState

# Any number will do, as long as nothing else takes the same advisory lock namespace.
JOB_DECISION_LOCKS = 4_021_002
_DECIDED: Final[dict[str, JobState]] = {"apply": "will_apply", "skip": "skipped"}


class JobNotFoundError(Exception):
    def __init__(self) -> None:
        super().__init__("there is no such job")


def decision_counts() -> ColumnElement[bool]:
    """Whether a decision still counts, given the posting it was made on. A yes to a posting that
    closed, or that closed and opened again, says nothing about the job as it is now."""
    return or_(
        JobDecisionRecord.decision == "skip",
        and_(
            JobPostingRecord.closed_at.is_(None),
            or_(
                JobPostingRecord.reopened_at.is_(None),
                JobDecisionRecord.decided_at > JobPostingRecord.reopened_at,
            ),
        ),
    )


def wants_to_apply() -> ColumnElement[bool]:
    """Whether a decision is a yes that counts, of a person who has not paused the agent."""
    paused = exists().where(
        AgentStateRecord.account_id == JobDecisionRecord.account_id, AgentStateRecord.paused
    )
    return and_(JobDecisionRecord.decision == "apply", decision_counts(), ~paused)


def decided_jobs(account_id: UUID) -> Select[UUID]:
    """The jobs, each with all its copies, that the account has decided on."""
    return (
        select(JobPostingRecord.same_job_id)
        .join(JobDecisionRecord, JobDecisionRecord.posting_id == JobPostingRecord.id)
        .where(JobDecisionRecord.account_id == account_id, decision_counts())
    )


async def record_decision(
    session: AsyncSession,
    account_id: UUID,
    posting_id: UUID,
    decision: Decision,
    *,
    by_agent: bool = False,
) -> JobState:
    job_id = await _take_turn(session, account_id, posting_id)
    await _withdraw_unsent_copies(session, account_id, job_id)
    state = await read_job_state(session, account_id, posting_id)
    if state == "applied" or (state == "closed" and decision == "apply"):
        return state
    statement = insert(JobDecisionRecord).values(
        account_id=account_id,
        posting_id=posting_id,
        decision=decision,
        by_agent=by_agent,
        decided_at=func.clock_timestamp(),
    )
    # An upsert's condition does not correlate, so this reads the stored decision by its key.
    stored_one_counts = exists().where(
        JobDecisionRecord.account_id == account_id,
        JobDecisionRecord.posting_id == posting_id,
        JobPostingRecord.id == posting_id,
        decision_counts(),
    )
    async with session.begin_nested() as write:
        await _forget_decisions(session, account_id, job_id, besides=posting_id)
        decided_anew = await session.scalar(
            statement.on_conflict_do_update(
                index_elements=[JobDecisionRecord.account_id, JobDecisionRecord.posting_id],
                set_={
                    "decision": statement.excluded.decision,
                    "by_agent": statement.excluded.by_agent,
                    "decided_at": statement.excluded.decided_at,
                },
                where=or_(
                    JobDecisionRecord.decision != statement.excluded.decision,
                    ~stored_one_counts,
                ),
            ).returning(JobDecisionRecord.decided_at)
        )
        if decided_anew is not None:
            await _forget_application(session, account_id, posting_id)
        state = await read_job_state(session, account_id, posting_id)
        if state == "closed" and decision == "apply":
            await write.rollback()
    return state


async def choose_for_the_person(session: AsyncSession, account_id: UUID, posting_id: UUID) -> bool:
    """False when they have decided on the job themselves, or it is gone."""
    job_id = await _take_turn(session, account_id, posting_id)
    decided = decided_jobs(account_id).where(JobPostingRecord.same_job_id == job_id)
    if await session.scalar(select(decided.exists())):
        return False
    state = await record_decision(session, account_id, posting_id, "apply", by_agent=True)
    return state == "will_apply"


async def _forget_application(session: AsyncSession, account_id: UUID, posting_id: UUID) -> None:
    """What was prepared under an earlier yes says nothing about the job as it is now."""
    await session.execute(
        delete(ApplicationRecord).where(
            ApplicationRecord.account_id == account_id, ApplicationRecord.posting_id == posting_id
        )
    )


async def undo_decision(session: AsyncSession, account_id: UUID, posting_id: UUID) -> JobState:
    """An application that is on its way cannot be taken back, so its yes stays. A job
    that autopilot chose is skipped, or it would choose it again."""
    job_id = await _take_turn(session, account_id, posting_id)
    if await _was_chosen_by_agent(session, account_id, job_id):
        return await record_decision(session, account_id, posting_id, "skip")
    await _withdraw_unsent_copies(session, account_id, job_id)
    if not await has_applied(session, account_id, job_id):
        await _forget_decisions(session, account_id, job_id)
    return await read_job_state(session, account_id, posting_id)


async def _was_chosen_by_agent(session: AsyncSession, account_id: UUID, job_id: UUID) -> bool:
    chosen = decided_jobs(account_id).where(
        JobPostingRecord.same_job_id == job_id, JobDecisionRecord.by_agent
    )
    return bool(await session.scalar(select(chosen.exists())))


async def _forget_decisions(
    session: AsyncSession, account_id: UUID, job_id: UUID, *, besides: UUID | None = None
) -> None:
    """One decision stands for all copies of a job, so an earlier one on a copy goes."""
    copies = select(JobPostingRecord.id).where(JobPostingRecord.same_job_id == job_id)
    if besides is not None:
        copies = copies.where(JobPostingRecord.id != besides)
    await session.execute(
        delete(JobDecisionRecord).where(
            JobDecisionRecord.account_id == account_id,
            JobDecisionRecord.posting_id.in_(copies),
        )
    )


async def _withdraw_unsent_copies(session: AsyncSession, account_id: UUID, job_id: UUID) -> None:
    copies = select(JobPostingRecord.id).where(JobPostingRecord.same_job_id == job_id)
    await lock_applications(
        session,
        ApplicationRecord.account_id == account_id,
        ApplicationRecord.posting_id.in_(copies),
    )
    # What the person says yes to once more goes on, and an approval that ends here was not renewed.
    submitted = exists().where(
        SubmissionRecord.account_id == ApplicationRecord.account_id,
        SubmissionRecord.posting_id == ApplicationRecord.posting_id,
    )
    await session.execute(
        update(ApplicationRecord)
        .where(
            ApplicationRecord.account_id == account_id,
            ApplicationRecord.posting_id.in_(copies),
            submitted,
        )
        .values(held_back=True)
    )
    await withdraw_unsent(session, account_id, copies)


async def _take_turn(session: AsyncSession, account_id: UUID, posting_id: UUID) -> UUID:
    await require_account(session, account_id)
    job_id = await hold_decision(session, account_id, posting_id)
    if job_id is None:
        raise JobNotFoundError
    return job_id


async def hold_decision(session: AsyncSession, account_id: UUID, posting_id: UUID) -> UUID | None:
    """The job of the posting, on which nobody else decides for this account until the transaction
    ends. What rests on the decision belongs in a later statement. None when there is no such job.
    """
    # Lock order: account, this pair's turn, decision rows; the posting only gets a key share.
    job_id = await session.scalar(
        select(JobPostingRecord.same_job_id).where(JobPostingRecord.id == posting_id)
    )
    if job_id is None:
        return None
    pair = func.hashtext(f"{account_id}:{job_id}")
    await session.execute(select(func.pg_advisory_xact_lock(JOB_DECISION_LOCKS, pair)))
    return job_id


async def read_job_state(session: AsyncSession, account_id: UUID, posting_id: UUID) -> JobState:
    """A skip of any copy counts here too; a yes counts only for the copy that was chosen."""
    posting = (
        await session.execute(
            select(JobPostingRecord.closed_at, JobPostingRecord.same_job_id).where(
                JobPostingRecord.id == posting_id
            )
        )
    ).one_or_none()
    if posting is None:
        raise JobNotFoundError
    if await has_applied(session, account_id, posting.same_job_id):
        return "applied"
    if posting.closed_at is not None:
        return "closed"
    latest = (
        await session.execute(
            select(JobDecisionRecord.decision, JobDecisionRecord.posting_id)
            .join(JobPostingRecord, JobPostingRecord.id == JobDecisionRecord.posting_id)
            .where(
                JobDecisionRecord.account_id == account_id,
                JobPostingRecord.same_job_id == posting.same_job_id,
                decision_counts(),
            )
            .order_by(JobDecisionRecord.decided_at.desc())
            .limit(1)
        )
    ).one_or_none()
    if latest is None or (latest.decision == "apply" and latest.posting_id != posting_id):
        return "undecided"
    return _DECIDED[latest.decision]
