import asyncio
import random
from collections.abc import Awaitable, Callable
from uuid import UUID

import pytest
from sqlalchemy import select

from applywell.db.accounts import AccountNotFoundError
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.events import events_of_all_accounts_after, prune_events
from applywell.db.models import ResumeRecord, SkippedQuestionRecord
from applywell.schemas.events import Event, ResumeChanged, ResumeEvent
from applywell.schemas.profile import RESUME_QUESTION
from applywell.schemas.stored_resumes import ResumeClaim
from applywell.services.profile import skip_questions
from applywell.services.resumes import keep_resume
from tests.conftest import add_account, count_blocked_on_a_lock, delete_account, eventually
from tests.db.test_resumes import (
    FIRST,
    SECOND,
    claim,
    claimed,
    fail,
    finish,
    keep,
    put_back,
    remove,
    wait,
)

type Change = Callable[[Database, ResumeClaim], Awaitable[object]]


async def events(database: Database) -> list[Event]:
    async with database.unit_of_work() as session:
        return await events_of_all_accounts_after(session, 0)


async def event_count(database: Database) -> int:
    return len(await events(database))


async def claim_again(database: Database, held: ResumeClaim) -> None:
    assert await claim(database, held.resume_id) is None


@pytest.mark.parametrize("outcome", [finish, fail, put_back, wait])
async def test_each_change_of_a_reading_is_an_event_that_holds_nothing_of_it(
    database: Database, account_id: UUID, outcome: Change
) -> None:
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)
    await outcome(database, held)
    await remove(database, account_id)

    recorded = await events(database)

    assert len(recorded) == 4
    for event in recorded:
        assert isinstance(event, ResumeEvent)
        assert (event.account_id, event.payload) == (account_id, ResumeChanged())
        assert event.payload.model_dump() == {}


@pytest.mark.parametrize("late", [finish, fail, put_back, wait, claim_again])
async def test_a_write_that_changes_no_row_is_no_event(
    database: Database, account_id: UUID, late: Change
) -> None:
    kept = await keep(database, account_id)
    stale = await claimed(database, kept.id)
    if late is not claim_again:
        await keep(database, account_id, SECOND)
    before = await event_count(database)

    await late(database, stale)

    assert await event_count(database) == before


async def test_only_news_about_a_file_is_an_event(database: Database, account_id: UUID) -> None:
    await remove(database, account_id)
    assert await event_count(database) == 0

    await keep(database, account_id)
    await keep(database, account_id)
    assert await event_count(database) == 1

    renamed = await keep(database, account_id, FIRST, "renamed.pdf")
    assert (renamed.file_name, await event_count(database)) == ("renamed.pdf", 2)

    await remove(database, account_id)
    await remove(database, account_id)
    assert await event_count(database) == 3


async def test_a_removal_that_is_refused_is_no_event(database: Database, account_id: UUID) -> None:
    old = await keep(database, account_id)
    await keep(database, account_id, SECOND)

    assert not await remove(database, account_id, old.id)

    assert await event_count(database) == 2


async def upload_again(database: Database, held: ResumeClaim) -> None:
    await keep(database, held.account_id, SECOND)


async def take_away(database: Database, held: ResumeClaim) -> None:
    await remove(database, held.account_id)


async def claim_once_due(database: Database, held: ResumeClaim) -> None:
    await claim(database, held.resume_id)


@pytest.mark.parametrize(
    "change", [finish, fail, put_back, wait, upload_again, take_away, claim_once_due]
)
async def test_a_change_and_an_account_deletion_do_not_deadlock(
    database: Database, account_id: UUID, change: Change
) -> None:
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)
    if change is claim_once_due:
        await put_back(database, held)

    async def blocked(count: int) -> None:
        async def reached() -> bool:
            return await count_blocked_on_a_lock(database) == count

        await eventually(reached)

    async with database.unit_of_work() as holder:
        row = select(ResumeRecord.id).where(ResumeRecord.id == kept.id)
        await holder.execute(row.with_for_update())
        changing = asyncio.ensure_future(change(database, held))
        await blocked(1)
        deleting = asyncio.create_task(delete_account(database, account_id))
        await blocked(2)

    await asyncio.gather(changing, deleting)


async def test_an_upload_that_ends_a_skip_and_an_account_deletion_do_not_deadlock(
    database: Database, account_id: UUID
) -> None:
    await skip_questions(account_id, {RESUME_QUESTION}, database=database)

    async with database.unit_of_work() as holder:
        row = select(SkippedQuestionRecord.kind).where(
            SkippedQuestionRecord.account_id == account_id
        )
        await holder.execute(row.with_for_update())
        uploading = asyncio.create_task(keep_resume(account_id, "cv.pdf", FIRST, database=database))

        async def waiting() -> bool:
            return await count_blocked_on_a_lock(database) == 1

        await eventually(waiting)
        deleting = asyncio.create_task(delete_account(database, account_id))

        async def both_waiting() -> bool:
            return await count_blocked_on_a_lock(database) == 2

        await eventually(both_waiting)

    await asyncio.gather(uploading, deleting)


async def test_an_upload_waiting_to_end_a_skip_holds_up_no_other_writer(
    database: Database, account_id: UUID
) -> None:
    other = await add_account(database, "other@example.com")
    await skip_questions(account_id, {RESUME_QUESTION}, database=database)

    async with database.unit_of_work() as holder:
        row = select(SkippedQuestionRecord.kind).where(
            SkippedQuestionRecord.account_id == account_id
        )
        await holder.execute(row.with_for_update())
        uploading = asyncio.create_task(keep_resume(account_id, "cv.pdf", FIRST, database=database))

        async def waiting() -> bool:
            return await count_blocked_on_a_lock(database) == 1

        await eventually(waiting)
        async with asyncio.timeout(5), database.unit_of_work() as session:
            await set_paused(session, other, True)

    await uploading


async def test_many_writers_prunes_and_deletions_finish_without_a_deadlock(
    database: Database,
) -> None:
    chance = random.Random(1)  # noqa: S311
    accounts = [await add_account(database, f"person{index}@example.com") for index in range(6)]

    async def read_it(account_id: UUID, outcome: Change) -> None:
        await skip_questions(account_id, {RESUME_QUESTION}, database=database)
        kept = await keep_resume(account_id, "cv.pdf", FIRST, database=database)
        held = await claim(database, kept.id)
        if held is not None:
            await outcome(database, held)
        await remove(database, account_id)

    async def pause(account_id: UUID, paused: bool) -> None:
        async with database.unit_of_work() as session:
            await set_paused(session, account_id, paused)

    async def prune() -> None:
        async with database.unit_of_work() as session:
            await prune_events(session, keep=5)

    async def delete_later(account_id: UUID, delay: float) -> None:
        await asyncio.sleep(delay)
        await delete_account(database, account_id)

    outcomes_of_a_reading: tuple[Change, ...] = (finish, fail, put_back, wait)
    work = [
        read_it(account_id, chance.choice(outcomes_of_a_reading)) for account_id in accounts * 5
    ]
    work += [pause(account_id, chance.random() < 0.5) for account_id in accounts * 3]
    work += [prune() for _ in range(15)]
    work += [delete_later(account_id, chance.uniform(0, 0.2)) for account_id in accounts[:3]]
    outcomes = await asyncio.gather(*work, return_exceptions=True)

    unexpected = [
        outcome
        for outcome in outcomes
        if outcome is not None and not isinstance(outcome, AccountNotFoundError)
    ]
    assert unexpected == []
