from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import GivenAnswerRecord
from applywell.schemas.application_answers import GivenAnswer

_GIVEN = GivenAnswerRecord


async def list_given_answers(session: AsyncSession, account_id: UUID) -> tuple[GivenAnswer, ...]:
    given = await session.execute(
        select(
            _GIVEN.question_key,
            _GIVEN.label,
            _GIVEN.value,
            _GIVEN.rests_on,
            _GIVEN.about,
            _GIVEN.facts_key,
            _GIVEN.counts_until,
        )
        .where(_GIVEN.account_id == account_id)
        .order_by(_GIVEN.given_at.desc(), _GIVEN.question_key)
    )
    return tuple(GivenAnswer.model_validate(row) for row in given.mappings())


async def keep_given_answer(session: AsyncSession, account_id: UUID, answer: GivenAnswer) -> None:
    statement = insert(_GIVEN).values(account_id=account_id, **answer.model_dump())
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_GIVEN.account_id, _GIVEN.question_key],
            set_={
                "label": statement.excluded.label,
                "value": statement.excluded.value,
                "rests_on": statement.excluded.rests_on,
                "about": statement.excluded.about,
                "facts_key": statement.excluded.facts_key,
                "counts_until": statement.excluded.counts_until,
                "given_at": func.now(),
            },
        )
    )


async def forget_given_answer(session: AsyncSession, account_id: UUID, question_key: str) -> None:
    await session.execute(
        delete(_GIVEN).where(_GIVEN.account_id == account_id, _GIVEN.question_key == question_key)
    )
