from dataclasses import dataclass

import pytest
from sqlalchemy import func, select, update

from applywell.clients.chat_model import (
    AiNotConfiguredError,
    InvalidModelAnswerError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.interviews import claim_interview, interviews_to_prepare
from applywell.db.models import InterviewRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.interviews import Interview, InterviewClaim
from applywell.schemas.llm import Provider
from applywell.services.applications import (
    ApplicationNotFoundError,
    record_applied_by_hand,
)
from applywell.services.interview_preparation import (
    give_up_on_interview,
    prepare_interview,
    put_back_interview_after,
    record_failed_interview,
)
from applywell.services.interviews import prepare_for_interview, read_interview
from applywell.services.preparation_waits import PreparationProblem
from tests.conftest import add_account, database_time
from tests.graphs.test_application import TODAY, ai, board_id, job
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_interview_questions import questions

__all__ = ["ai", "board_id", "job"]

QUESTION = "How would you look after an orchard?"
QUOTA = QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, 300.0)


@dataclass(frozen=True)
class Preparing:
    database: Database
    settings: Settings
    job: WantedJob

    async def ask(self) -> bool:
        return await prepare_for_interview(self.job, database=self.database)

    async def interview(self) -> Interview | None:
        return (await read_interview(self.job, database=self.database)).interview

    async def due(self) -> list[WantedJob]:
        async with self.database.unit_of_work() as session:
            return list(await interviews_to_prepare(session, 10))

    async def try_claim(self) -> InterviewClaim | None:
        async with self.database.unit_of_work() as session:
            return await claim_interview(session, self.job, 60)

    async def claim(self) -> InterviewClaim:
        claimed = await self.try_claim()
        assert claimed is not None
        return claimed

    async def prepare(self, claimed: InterviewClaim) -> None:
        await prepare_interview(
            claimed, today=TODAY, database=self.database, settings=self.settings
        )

    async def put_back(self, error: PreparationProblem, claimed: InterviewClaim) -> None:
        await put_back_interview_after(
            error, claimed, database=self.database, settings=self.settings
        )

    async def end_wait(self) -> None:
        async with self.database.unit_of_work() as session:
            await session.execute(
                update(InterviewRecord).values(next_step_at=func.now(), leased_until=None)
            )

    async def record(self) -> InterviewRecord:
        async with self.database.unit_of_work() as session:
            return (await session.scalars(select(InterviewRecord))).one()

    async def seconds_to_wait(self) -> float:
        next_step_at = (await self.record()).next_step_at
        assert next_step_at is not None
        return (next_step_at - await database_time(self.database)).total_seconds()


@pytest.fixture
async def preparing(database: Database, ai: Settings, job: WantedJob) -> Preparing:
    """For a job the person has applied for, and whose post was read."""
    await was_read(database, job.posting_id, Asks("skill", ("orchards",)))
    assert await record_applied_by_hand(job, database=database)
    return Preparing(database, ai, job)


async def test_an_interview_is_prepared_when_the_person_asks(
    preparing: Preparing, use_model: UseModel
) -> None:
    use_model(questions((1, QUESTION, ())))
    assert await preparing.interview() is None
    assert await preparing.due() == []

    assert await preparing.ask()
    assert await preparing.interview() == Interview(state="asked")
    assert await preparing.due() == [preparing.job]
    await preparing.prepare(await preparing.claim())

    interview = await preparing.interview()
    assert interview is not None
    assert (interview.state, [one.text for one in interview.questions]) == ("ready", [QUESTION])
    assert await preparing.due() == []


async def test_new_questions_take_the_place_of_the_earlier_ones(
    preparing: Preparing, use_model: UseModel
) -> None:
    other = "What does an orchard need in winter?"
    use_model(questions((1, QUESTION, ())), questions((1, other, ())))
    for _ in range(2):
        assert await preparing.ask()
        await preparing.prepare(await preparing.claim())

    interview = await preparing.interview()
    assert interview is not None
    assert [one.text for one in interview.questions] == [other]


async def test_asking_twice_does_not_start_twice(preparing: Preparing) -> None:
    await preparing.ask()
    await preparing.claim()

    assert await preparing.ask()
    assert await preparing.try_claim() is None


async def test_only_who_has_applied_can_ask(database: Database, job: WantedJob) -> None:
    await was_read(database, job.posting_id, Asks("skill", ("orchards",)))

    assert not await prepare_for_interview(job, database=database)


async def test_a_post_that_was_not_read_gives_nothing_to_rest_on(
    database: Database, job: WantedJob
) -> None:
    await record_applied_by_hand(job, database=database)

    assert not await prepare_for_interview(job, database=database)


async def test_nobody_reaches_the_interview_of_another_account(preparing: Preparing) -> None:
    stranger = await add_account(preparing.database, "other@example.com")
    theirs = preparing.job.model_copy(update={"account_id": stranger})

    with pytest.raises(ApplicationNotFoundError):
        await read_interview(theirs, database=preparing.database)
    with pytest.raises(ApplicationNotFoundError):
        await prepare_for_interview(theirs, database=preparing.database)


async def test_without_a_usable_question_it_was_not_made(
    preparing: Preparing, use_model: UseModel
) -> None:
    use_model(questions())
    await preparing.ask()

    await preparing.prepare(await preparing.claim())

    assert await preparing.interview() == Interview(state="not_made")
    assert await preparing.ask()


@pytest.mark.parametrize(("error", "seconds"), [(QUOTA, 300), (AiNotConfiguredError(), 900)])
async def test_an_ai_that_cannot_serve_costs_no_attempt(
    preparing: Preparing, error: PreparationProblem, seconds: float
) -> None:
    await preparing.ask()

    await preparing.put_back(error, await preparing.claim())

    record = await preparing.record()
    assert (record.state, record.leased_until, record.unfinished_claims) == ("asked", None, 0)
    assert await preparing.seconds_to_wait() == pytest.approx(seconds, abs=5)


async def test_after_too_many_failures_it_was_not_made(preparing: Preparing) -> None:
    await preparing.ask()
    waits: list[float] = []
    for _ in range(2):
        await preparing.put_back(InvalidModelAnswerError("made up"), await preparing.claim())
        waits.append(await preparing.seconds_to_wait())
        await preparing.end_wait()

    await record_failed_interview(
        await preparing.claim(), database=preparing.database, settings=preparing.settings
    )

    assert waits == pytest.approx([60, 120], abs=5)
    assert await preparing.interview() == Interview(state="not_made")


async def test_attempts_that_ended_with_their_process_are_counted(preparing: Preparing) -> None:
    await preparing.ask()
    for _ in range(3):
        claimed = await preparing.claim()
        assert not await give_up(preparing, claimed)
        await preparing.end_wait()

    assert await give_up(preparing, await preparing.claim())
    assert await preparing.interview() == Interview(state="not_made")


async def give_up(preparing: Preparing, claimed: InterviewClaim) -> bool:
    return await give_up_on_interview(
        claimed, database=preparing.database, settings=preparing.settings
    )


async def test_a_late_preparation_writes_nothing(preparing: Preparing, use_model: UseModel) -> None:
    use_model(questions((1, QUESTION, ())))
    await preparing.ask()
    late = await preparing.claim()
    await preparing.end_wait()
    await preparing.claim()

    await preparing.prepare(late)

    assert await preparing.interview() == Interview(state="asked")
