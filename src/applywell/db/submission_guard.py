"""What is sent stays sent. Everything that would change or repeat an application asks here."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, Select, delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased

from applywell.db.models import ApplicationRecord, JobPostingRecord, SubmissionRecord
from applywell.schemas.submission_states import BEGUN_STATES


async def lock_applications(session: AsyncSession, *which: ColumnElement[bool]) -> Sequence[UUID]:
    """Everybody takes the application before its submission. What is decided from the submission
    belongs in a later statement, which sees what others have done to it until then."""
    locked = await session.scalars(
        select(ApplicationRecord.id).where(*which).order_by(ApplicationRecord.id).with_for_update()
    )
    return locked.all()


def begun_for(
    account_id: InstrumentedAttribute[UUID], posting_id: InstrumentedAttribute[UUID]
) -> ColumnElement[bool]:
    begun = aliased(SubmissionRecord)
    return exists().where(
        begun.account_id == account_id,
        begun.posting_id == posting_id,
        begun.state.in_(BEGUN_STATES),
    )


async def has_begun(session: AsyncSession, account_id: UUID, posting_id: UUID) -> bool:
    found = await session.scalar(
        select(SubmissionRecord.id).where(
            SubmissionRecord.account_id == account_id,
            SubmissionRecord.posting_id == posting_id,
            SubmissionRecord.state.in_(BEGUN_STATES),
        )
    )
    return found is not None


def jobs_applied_to(account_id: UUID) -> Select[UUID]:
    """The jobs, each with all its copies, that the account has sent an application to."""
    return (
        select(JobPostingRecord.same_job_id)
        .join(SubmissionRecord, SubmissionRecord.posting_id == JobPostingRecord.id)
        .where(SubmissionRecord.account_id == account_id, SubmissionRecord.state.in_(BEGUN_STATES))
    )


async def has_applied(session: AsyncSession, account_id: UUID, job_id: UUID) -> bool:
    applied = jobs_applied_to(account_id).where(JobPostingRecord.same_job_id == job_id)
    return bool(await session.scalar(select(applied.exists())))


async def withdraw_unsent(
    session: AsyncSession, account_id: UUID, posting_ids: Sequence[UUID] | Select[UUID]
) -> bool:
    """Waits for a sending that is just beginning, and then leaves it alone. True when something
    was withdrawn."""
    withdrawn = await session.scalars(
        delete(SubmissionRecord)
        .where(
            SubmissionRecord.account_id == account_id,
            SubmissionRecord.posting_id.in_(posting_ids),
            SubmissionRecord.state.not_in(BEGUN_STATES),
        )
        .returning(SubmissionRecord.id)
    )
    return bool(withdrawn.all())
