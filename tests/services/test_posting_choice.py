from collections.abc import Awaitable, Callable
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy import func, update

from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.models import PostingReadingRecord, ResumeRecord
from applywell.db.posting_readings import (
    claim_posting_reading,
    fail_posting_reading,
    put_back_failed_posting_reading,
    wait_for_ai,
)
from applywell.schemas.profile import JobPreferences
from applywell.schemas.requirements import PostingReadingFailure
from applywell.services import posting_choice
from applywell.services.open_jobs import read_best_jobs
from applywell.services.posting_choice import choose_postings_to_read
from applywell.services.profile import save_job_preferences
from tests.conftest import add_account, delete_account
from tests.services.reading_samples import upload
from tests.services.test_open_jobs import (
    TODAY,
    Job,
    add_board,
    add_job,
    choose,
    days_before,
    decide,
)

type Choose = Callable[..., Awaitable[tuple[UUID, ...]]]


@pytest.fixture
def chosen(database: Database, settings: Settings) -> Choose:
    ai = {"llm_model": "groq:openai/gpt-oss-120b", "llm_api_key": SecretStr("a-key")}

    async def chosen(**changes: object) -> tuple[UUID, ...]:
        return await choose_postings_to_read(
            today=TODAY, database=database, settings=settings.model_copy(update=ai | changes)
        )

    return chosen


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


async def looks_for(database: Database, account_id: UUID, role: str) -> None:
    await choose(database, account_id, "us")
    preferences = JobPreferences(
        roles=(role,), workplaces=frozenset({"onsite"}), open_to_relocation=False
    )
    await save_job_preferences(account_id, preferences, database=database)


@pytest.fixture
async def gardener(database: Database, account_id: UUID) -> UUID:
    await looks_for(database, account_id, "Gardener")
    return account_id


async def add_text(database: Database, board_id: UUID, title: str, *, age: int) -> UUID:
    job = Job(description=f"Text of {title}, {age}.", published=days_before(age))
    return await add_job(database, board_id, title, job)


async def test_the_best_unread_jobs_come_first_and_only_those_that_fit(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    older = await add_text(database, board_id, "Gardener", age=3)
    newer = await add_text(database, board_id, "Gardener", age=1)
    await add_text(database, board_id, "Welder", age=0)
    skipped = await add_text(database, board_id, "Gardener", age=2)
    await decide(database, gardener, skipped, "skip")

    assert await chosen() == (newer, older)
    assert await chosen(posting_sweep_limit=1) == (newer,)
    assert await chosen(posting_reading_jobs_per_account=1) == (newer,)


async def test_accounts_take_turns(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    await looks_for(database, await add_account(database, "other@example.com"), "Welder")
    gardening = [await add_text(database, board_id, "Gardener", age=age) for age in (1, 2, 3)]
    welding = await add_text(database, board_id, "Welder", age=9)

    first, second, *rest = await chosen()

    assert {first, second} == {gardening[0], welding}
    assert rest == gardening[1:]
    assert len(await chosen(posting_reading_accounts_at_once=1)) in (1, 3)


async def test_one_text_is_chosen_once(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    newest = Job(description="Prune.", published=days_before(1))
    first = await add_job(database, board_id, "Gardener", newest)
    await add_job(
        database, board_id, "Gardener", Job(description="Prune.", published=days_before(2))
    )

    assert await chosen() == (first,)


async def test_what_is_read_failed_held_or_put_off_is_passed_over_until_it_is_due(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    failed, held, put_off, unread = [
        await add_text(database, board_id, "Gardener", age=age) for age in (1, 2, 3, 4)
    ]
    async with database.unit_of_work() as session:
        claims = [
            await claim_posting_reading(session, posting_id, 60)
            for posting_id in (failed, held, put_off)
        ]
        assert claims[0] is not None
        assert claims[2] is not None
        await fail_posting_reading(session, claims[0], PostingReadingFailure.TOO_LONG)
        await put_back_failed_posting_reading(session, claims[2], 60)

    assert await chosen() == (unread,)

    async with database.unit_of_work() as session:
        await session.execute(
            update(PostingReadingRecord)
            .where(PostingReadingRecord.text_key == claims[2].text_key)
            .values(next_reading_at=func.now())
        )
    assert await chosen() == (put_off, unread)


async def test_no_more_are_chosen_than_the_day_has_left(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    first, second, _ = [
        await add_text(database, board_id, "Gardener", age=age) for age in (1, 2, 3)
    ]
    async with database.unit_of_work() as session:
        assert await claim_posting_reading(session, first, 60)

    assert await chosen(posting_reading_per_day=2) == (second,)
    assert await chosen(posting_reading_per_day=1) == ()
    assert await chosen(posting_reading_per_day=0) == ()


async def test_nothing_is_chosen_while_the_ai_rests(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    held, other = [await add_text(database, board_id, "Gardener", age=age) for age in (1, 2)]
    async with database.unit_of_work() as session:
        claim = await claim_posting_reading(session, held, 60)
        assert claim is not None
        await wait_for_ai(session, claim, 600)
    assert await chosen() == ()

    async with database.unit_of_work() as session:
        await session.execute(update(PostingReadingRecord).values(next_reading_at=func.now()))
    assert await chosen() == (held, other)


async def test_a_resume_that_waits_goes_first(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    posting_id = await add_text(database, board_id, "Gardener", age=1)
    await upload(database, gardener)
    assert await chosen() == ()

    async with database.unit_of_work() as session:
        await session.execute(
            update(ResumeRecord).values(next_reading_at=None, failure="internal_error")
        )
    assert await chosen() == (posting_id,)


async def test_nothing_is_read_for_a_paused_account_or_without_an_ai(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    posting_id = await add_text(database, board_id, "Gardener", age=1)
    assert await chosen(llm_model=None, llm_api_key=None) == ()

    async with database.unit_of_work() as session:
        await set_paused(session, gardener, True)
    assert await chosen() == ()

    async with database.unit_of_work() as session:
        await set_paused(session, gardener, False)
    assert await chosen() == (posting_id,)


async def test_an_account_that_said_nothing_of_itself_is_passed_over(
    database: Database, gardener: UUID, board_id: UUID, chosen: Choose
) -> None:
    await add_account(database, "new@example.com")
    await choose(database, await add_account(database, "country@example.com"), "us")
    posting_id = await add_text(database, board_id, "Gardener", age=1)

    assert await chosen() == (posting_id,)


async def test_an_account_deleted_meanwhile_is_passed_over(
    database: Database,
    gardener: UUID,
    board_id: UUID,
    chosen: Choose,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await add_text(database, board_id, "Gardener", age=1)

    async def deleted_first(account_id: UUID, **asked: object) -> tuple[UUID, ...]:
        await delete_account(database, account_id)
        return await read_best_jobs(account_id, today=TODAY, limit=1, database=database)

    monkeypatch.setattr(posting_choice, "read_best_jobs", deleted_first)

    assert await chosen() == ()
