from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Protocol
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select, update

from applywell.clients.chat_model import (
    AccountLimitError,
    AiNotConfiguredError,
    InvalidModelAnswerError,
    ModelProviderError,
    NetworkFailure,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobPostingRecord, PostingReadingRecord
from applywell.db.posting_readings import claim_posting_reading, count_readings_of_last_day
from applywell.schemas.llm import Provider
from applywell.schemas.requirements import (
    PostingClaim,
    PostingReadingFailure,
    PostingRequirements,
)
from applywell.services import posting_reading
from applywell.services.posting_reading import (
    give_up_if_interrupted,
    read_claimed_posting,
    record_breakage,
    record_overrun,
)
from applywell.services.posting_requirements import PostingTooLongError, UnsupportedLanguageError
from tests.conftest import database_time
from tests.services.posting_requirements.answers import answering, item, names_of
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_open_jobs import Job, add_board, add_job

TITLE = "Line cook"
POSTING = "Requirements\n\n- Knife skills\n\nBenefits\n\n- Staff meals"
PROVIDER = Provider.GROQ
QUOTA = QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 7200)


class Record(Protocol):
    async def __call__(
        self, claim: PostingClaim, *, database: Database, settings: Settings
    ) -> None: ...


ALLOWED_LATENESS = timedelta(seconds=20)


@pytest.fixture
def ai(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "llm_model": "groq:openai/gpt-oss-120b",
            "llm_api_key": SecretStr("a-key"),
            "llm_max_retries": 0,
        }
    )


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-kitchen", "Example Kitchen")


@pytest.fixture
async def posting_id(database: Database, board_id: UUID) -> UUID:
    return await add_job(database, board_id, TITLE, Job(description=POSTING))


async def try_claim(database: Database, posting_id: UUID) -> PostingClaim | None:
    async with database.unit_of_work() as session:
        return await claim_posting_reading(session, posting_id, 60)


async def claimed(database: Database, posting_id: UUID) -> PostingClaim:
    claim = await try_claim(database, posting_id)
    assert claim is not None
    return claim


async def readings(database: Database) -> list[PostingReadingRecord]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(PostingReadingRecord)))


async def only_reading(database: Database) -> PostingReadingRecord:
    [reading] = await readings(database)
    return reading


async def make_due(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(PostingReadingRecord).values(next_reading_at=func.now(), leased_until=None)
        )


async def read_with(database: Database, posting_id: UUID, settings: Settings) -> None:
    claim = await claimed(database, posting_id)
    await read_claimed_posting(claim, database=database, settings=settings)


type Fail = Callable[[UUID, Exception], Awaitable[None]]


@pytest.fixture
def fail(database: Database, ai: Settings, monkeypatch: pytest.MonkeyPatch) -> Fail:
    """Reads a posting with a reader that raises the error."""

    async def fail(posting_id: UUID, error: Exception) -> None:
        async def extract(title: str, description: str, settings: Settings) -> PostingRequirements:
            raise error

        monkeypatch.setattr(posting_reading, "extract_posting_requirements", extract)
        with pytest.raises(type(error)):
            await read_with(database, posting_id, ai)

    return fail


@pytest.fixture
async def other_id(database: Database, board_id: UUID) -> UUID:
    return await add_job(database, board_id, "Head cook", Job(description=POSTING))


async def assert_due_in(
    database: Database, seconds: float, *, attempts_spent: int, waits_for_ai: bool
) -> None:
    reading = await only_reading(database)
    assert (reading.failure, reading.read_at, reading.leased_until) == (None, None, None)
    assert (reading.unfinished_claims, reading.waits_for_ai) == (attempts_spent, waits_for_ai)
    assert reading.next_reading_at is not None
    left = reading.next_reading_at - await database_time(database)
    assert timedelta(seconds=seconds) - ALLOWED_LATENESS < left <= timedelta(seconds=seconds)


async def test_what_a_posting_asks_is_kept_and_not_read_again(
    database: Database, posting_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(answering(item(TITLE, POSTING, "Knife skills")))

    await read_with(database, posting_id, ai)

    reading = await only_reading(database)
    kept = PostingRequirements.model_validate(reading.requirements)
    assert [names_of(one) for one in kept.requirements] == [("Knife skills",)]
    assert reading.read_at is not None
    assert (reading.next_reading_at, reading.leased_until, reading.failure) == (None, None, None)
    assert reading.unfinished_claims == 0
    assert await try_claim(database, posting_id) is None


async def test_postings_of_one_text_share_its_reading_and_another_title_is_another_text(
    database: Database, board_id: UUID, posting_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    same = await add_job(database, board_id, TITLE, Job(description=POSTING))
    other = await add_job(database, board_id, "Head cook", Job(description=POSTING))
    use_model(answering(item(TITLE, POSTING, "Knife skills")))

    await read_with(database, posting_id, ai)

    assert await try_claim(database, same) is None
    assert await try_claim(database, other) is not None


async def test_a_posting_whose_text_changed_is_read_again(
    database: Database, posting_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(answering(item(TITLE, POSTING, "Knife skills")))
    await read_with(database, posting_id, ai)
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(description=f"{POSTING}\n- Dinner"))

    claim = await claimed(database, posting_id)

    assert claim.description.endswith("Dinner")
    assert len(await readings(database)) == 2


async def test_a_posting_is_claimed_once_until_its_lease_ends(
    database: Database, posting_id: UUID
) -> None:
    first = await claimed(database, posting_id)

    assert await try_claim(database, posting_id) is None
    await make_due(database)
    second = await claimed(database, posting_id)

    assert (first.attempt, second.attempt) == (1, 2)
    assert (first.title, first.description) == (TITLE, POSTING)


async def test_a_closed_or_unknown_posting_is_not_claimed(
    database: Database, board_id: UUID
) -> None:
    closed = await add_job(database, board_id, TITLE, Job(closed=True))

    assert await try_claim(database, closed) is None
    assert await try_claim(database, uuid4()) is None
    assert await readings(database) == []


async def test_a_run_that_lost_its_claim_writes_nothing(
    database: Database, posting_id: UUID, ai: Settings, use_model: UseModel
) -> None:
    use_model(answering(item(TITLE, POSTING, "Knife skills")))
    late = await claimed(database, posting_id)
    await make_due(database)
    current = await claimed(database, posting_id)

    await read_claimed_posting(late, database=database, settings=ai)
    await record_breakage(late, database=database, settings=ai)

    reading = await only_reading(database)
    assert (reading.read_at, reading.failure) == (None, None)
    assert reading.leased_until == current.leased_until


@pytest.mark.parametrize(
    ("error", "failure"),
    [
        (PostingTooLongError(9, 8), PostingReadingFailure.TOO_LONG),
        (UnsupportedLanguageError(), PostingReadingFailure.NOT_ENGLISH),
    ],
)
async def test_a_text_that_can_never_be_read_is_final_at_once(
    database: Database,
    posting_id: UUID,
    fail: Fail,
    error: Exception,
    failure: PostingReadingFailure,
) -> None:
    await fail(posting_id, error)

    reading = await only_reading(database)
    assert (reading.failure, reading.next_reading_at, reading.unfinished_claims) == (
        failure,
        None,
        0,
    )
    assert await try_claim(database, posting_id) is None


@pytest.mark.parametrize(
    "case",
    [
        (QUOTA, 7200),
        (QuotaUsedUpError(PROVIDER, "RateLimitError", 429, 8), 60),
        (QuotaUsedUpError(PROVIDER, "RateLimitError", 429, None), 900),
        (AccountLimitError(PROVIDER, "APIStatusError", 402), 900),
        (AiNotConfiguredError(), 900),
        (ModelProviderError(PROVIDER, "InternalServerError", 503, None), 900),
        (ModelProviderError(PROVIDER, "Timeout", None, NetworkFailure.TIMED_OUT), 900),
    ],
    ids=["stated", "stated short", "not stated", "no credit", "no AI", "outage", "network"],
)
async def test_an_ai_that_does_not_serve_holds_back_every_posting_and_costs_no_attempt(
    database: Database,
    posting_id: UUID,
    other_id: UUID,
    fail: Fail,
    case: tuple[Exception, float],
) -> None:
    error, wait = case
    await fail(posting_id, error)

    await assert_due_in(database, wait, attempts_spent=0, waits_for_ai=True)
    assert await try_claim(database, other_id) is None
    await make_due(database)
    assert await try_claim(database, other_id) is not None
    assert (await claimed(database, posting_id)).attempt == 1


@pytest.mark.parametrize(
    "error",
    [
        InvalidModelAnswerError(),
        ModelProviderError(PROVIDER, "BadRequestError", 400, None),
    ],
)
async def test_an_unusable_answer_is_tried_again_later_each_time_and_then_final(
    database: Database,
    posting_id: UUID,
    other_id: UUID,
    fail: Fail,
    error: Exception,
) -> None:
    for attempt, wait in ((1, 60), (2, 120)):
        await fail(posting_id, error)
        await assert_due_in(database, wait, attempts_spent=attempt, waits_for_ai=False)
        await make_due(database)
    await fail(posting_id, error)

    reading = await only_reading(database)
    assert (reading.failure, reading.next_reading_at) == ("ai_unusable", None)
    assert await try_claim(database, other_id) is not None


async def test_a_growing_wait_stops_at_the_longest(
    database: Database, posting_id: UUID, ai: Settings
) -> None:
    patient = ai.model_copy(update={"posting_reading_max_attempts": 20})
    claim = (await claimed(database, posting_id)).model_copy(update={"attempt": 12})

    await record_overrun(claim, database=database, settings=patient)

    await assert_due_in(database, 900, attempts_spent=1, waits_for_ai=False)


@pytest.mark.parametrize(
    ("record", "failure"),
    [(record_overrun, "reading_timed_out"), (record_breakage, "internal_error")],
)
async def test_a_run_that_did_not_end_by_itself_is_an_attempt(
    database: Database,
    posting_id: UUID,
    ai: Settings,
    record: Record,
    failure: str,
) -> None:
    once = ai.model_copy(update={"posting_reading_max_attempts": 1})

    await record(await claimed(database, posting_id), database=database, settings=once)

    assert (await only_reading(database)).failure == failure


async def test_a_reading_interrupted_too_often_is_given_up(
    database: Database, posting_id: UUID, ai: Settings
) -> None:
    for _ in range(3):
        claim = await claimed(database, posting_id)
        assert not await give_up_if_interrupted(claim, database=database, settings=ai)
        await make_due(database)

    claim = await claimed(database, posting_id)

    assert await give_up_if_interrupted(claim, database=database, settings=ai)
    assert (await only_reading(database)).failure == "interrupted_too_often"


async def test_only_what_was_started_in_the_last_day_is_counted(
    database: Database, board_id: UUID, posting_id: UUID
) -> None:
    await claimed(database, posting_id)
    async with database.unit_of_work() as session:
        await session.execute(
            update(PostingReadingRecord).values(started_at=func.now() - timedelta(hours=25))
        )
    await claimed(database, await add_job(database, board_id, "Head cook"))

    async with database.unit_of_work() as session:
        assert await count_readings_of_last_day(session) == 1
