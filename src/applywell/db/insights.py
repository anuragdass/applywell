from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import JobBoardRecord, JobPostingRecord, SubmissionRecord
from applywell.schemas.insights import EndedSubmission


async def list_ended_submissions(
    session: AsyncSession, account_id: UUID
) -> tuple[EndedSubmission, ...]:
    ended = await session.execute(
        select(
            SubmissionRecord.posting_id,
            SubmissionRecord.state,
            SubmissionRecord.by_agent,
            SubmissionRecord.ended_at,
            SubmissionRecord.stop,
            JobBoardRecord.platform,
            JobPostingRecord.markets,
        )
        .join(JobPostingRecord, JobPostingRecord.id == SubmissionRecord.posting_id)
        .join(JobBoardRecord, JobBoardRecord.id == JobPostingRecord.board_id)
        .where(
            SubmissionRecord.account_id == account_id,
            SubmissionRecord.state.in_(("sent", "by_hand", "unconfirmed", "stopped")),
        )
    )
    return tuple(EndedSubmission.model_validate(row) for row in ended.mappings())
