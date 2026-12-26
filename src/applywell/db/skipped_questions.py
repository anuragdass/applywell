from collections.abc import Set as AbstractSet
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import SkippedQuestionRecord
from applywell.schemas.profile import SkippableKind, SkippedQuestions


async def add_skipped_questions(
    session: AsyncSession, account_id: UUID, kinds: AbstractSet[SkippableKind]
) -> None:
    await require_account(session, account_id)
    if not kinds:
        return
    # One order for every batch, so two of them cannot each hold the row the other waits for.
    rows = [{"account_id": account_id, "kind": kind} for kind in sorted(kinds)]
    await session.execute(insert(SkippedQuestionRecord).values(rows).on_conflict_do_nothing())


async def remove_skipped_question(
    session: AsyncSession, account_id: UUID, kind: SkippableKind
) -> None:
    await require_account(session, account_id)
    await session.execute(
        delete(SkippedQuestionRecord).where(
            SkippedQuestionRecord.account_id == account_id, SkippedQuestionRecord.kind == kind
        )
    )


async def list_skipped_questions(session: AsyncSession, account_id: UUID) -> SkippedQuestions:
    kinds = await session.scalars(
        select(SkippedQuestionRecord.kind).where(SkippedQuestionRecord.account_id == account_id)
    )
    return SkippedQuestions.model_validate({"kinds": frozenset(kinds)})
