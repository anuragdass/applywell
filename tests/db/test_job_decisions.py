import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from itertools import product
from typing import Final, LiteralString
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.job_decisions import (
    JobNotFoundError,
    read_job_state,
    record_decision,
    undo_decision,
)
from applywell.db.job_postings import add_job_board, save_listing, start_board_read
from applywell.db.models import AccountRecord, JobDecisionRecord, JobPostingRecord
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.job_decisions import DecisionAction, JobState
from applywell.schemas.jobs import BoardListing, JobPosting
from applywell.services.job_decisions import decide_on_job
from applywell.services.listing_reading import read_places_and_experience
from tests.conftest import add_account, delete_account, eventually, is_blocked_on_a_lock


def listing(*external_ids: str, title: str = "Gardener") -> BoardListing:
    return BoardListing(
        postings=tuple(
            JobPosting(
                platform="greenhouse",
                board="example-orchard",
                external_id=external_id,
                company=None,
                title=title,
                locations=(),
                workplace=None,
                description="Grow things.",
                url=f"https://jobs.example.com/{external_id}",
                published_at=None,
                updated_at=None,
            )
            for external_id in external_ids
        ),
        rejected=(),
    )


async def refresh(database: Database, board_id: UUID, found: BoardListing) -> None:
    listing_with_readings = await read_places_and_experience(found)
    async with database.unit_of_work() as session:
        read = await start_board_read(session, board_id)
    async with database.unit_of_work() as session:
        await save_listing(session, read, listing_with_readings)


@pytest.fixture
async def board_id(database: Database) -> UUID:
    async with database.unit_of_work() as session:
        address = JobBoardAddress(platform="greenhouse", name="example-orchard")
        board = await add_job_board(session, address)
    await refresh(database, board.id, listing("1"))
    return board.id


async def only_posting(database: Database) -> UUID:
    async with database.unit_of_work() as session:
        return (await session.scalars(select(JobPostingRecord.id))).one()


@pytest.fixture
async def posting_id(database: Database, board_id: UUID) -> UUID:
    return await only_posting(database)


async def decide(
    database: Database, account_id: UUID, posting_id: UUID, action: DecisionAction
) -> JobState:
    return await decide_on_job(account_id, posting_id, action, database=database)


async def state_of(database: Database, account_id: UUID, posting_id: UUID) -> JobState:
    async with database.unit_of_work() as session:
        return await read_job_state(session, account_id, posting_id)


async def stored(database: Database) -> dict[UUID, tuple[str, datetime]]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(JobDecisionRecord))
        return {record.account_id: (record.decision, record.decided_at) for record in records}


@pytest.mark.parametrize(("action", "state"), [("apply", "will_apply"), ("skip", "skipped")])
async def test_a_choice_sent_twice_keeps_its_first_time_and_can_be_undone(
    database: Database,
    account_id: UUID,
    posting_id: UUID,
    action: DecisionAction,
    state: JobState,
) -> None:
    assert await state_of(database, account_id, posting_id) == "undecided"
    assert await decide(database, account_id, posting_id, action) == state
    first = await stored(database)

    assert await decide(database, account_id, posting_id, action) == state
    assert await stored(database) == first
    assert await state_of(database, account_id, posting_id) == state

    assert await decide(database, account_id, posting_id, "undo") == "undecided"
    assert await decide(database, account_id, posting_id, "undo") == "undecided"
    assert await stored(database) == {}


async def test_a_new_choice_replaces_the_old_one(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "apply")
    _, first_time = (await stored(database))[account_id]

    assert await decide(database, account_id, posting_id, "skip") == "skipped"

    decision, decided_at = (await stored(database))[account_id]
    assert decision == "skip"
    assert decided_at > first_time


@pytest.mark.parametrize("before", [None, "skip"])
async def test_a_closed_job_cannot_be_set_to_apply(
    database: Database,
    account_id: UUID,
    board_id: UUID,
    posting_id: UUID,
    before: DecisionAction | None,
) -> None:
    if before:
        await decide(database, account_id, posting_id, before)
    unchanged = await stored(database)
    await refresh(database, board_id, listing())

    assert await decide(database, account_id, posting_id, "apply") == "closed"
    assert await stored(database) == unchanged


async def test_skip_and_undo_on_a_closed_job_say_closed(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await refresh(database, board_id, listing())

    assert await decide(database, account_id, posting_id, "skip") == "closed"
    await refresh(database, board_id, listing("1"))
    assert await state_of(database, account_id, posting_id) == "skipped"

    await refresh(database, board_id, listing())
    assert await decide(database, account_id, posting_id, "undo") == "closed"
    assert await stored(database) == {}


async def reopened_at(database: Database) -> datetime | None:
    async with database.unit_of_work() as session:
        return (await session.scalars(select(JobPostingRecord.reopened_at))).one()


async def close_and_reopen(database: Database, board_id: UUID) -> None:
    await refresh(database, board_id, listing())
    await refresh(database, board_id, listing("1"))


async def test_an_apply_from_before_a_reopening_no_longer_counts(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "apply")
    chosen = await stored(database)

    await refresh(database, board_id, listing())
    assert await state_of(database, account_id, posting_id) == "closed"
    assert await decide(database, account_id, posting_id, "apply") == "closed"
    await refresh(database, board_id, listing("1"))

    assert await state_of(database, account_id, posting_id) == "undecided"
    assert await stored(database) == chosen

    assert await decide(database, account_id, posting_id, "apply") == "will_apply"
    again = await stored(database)
    moment = await reopened_at(database)
    assert moment is not None
    assert again[account_id][1] > moment
    await refresh(database, board_id, listing("1", title="Head gardener"))
    assert await decide(database, account_id, posting_id, "apply") == "will_apply"
    assert await stored(database) == again
    assert await reopened_at(database) == moment


@pytest.mark.parametrize("action", ["skip", "undo"])
async def test_an_apply_that_no_longer_counts_can_be_replaced_or_undone(
    database: Database,
    account_id: UUID,
    board_id: UUID,
    posting_id: UUID,
    action: DecisionAction,
) -> None:
    await decide(database, account_id, posting_id, "apply")
    await close_and_reopen(database, board_id)

    assert await decide(database, account_id, posting_id, action) == AFTER[action]
    assert await state_of(database, account_id, posting_id) == AFTER[action]
    assert [decision for decision, _ in (await stored(database)).values()] == (
        ["skip"] if action == "skip" else []
    )


async def test_a_skip_still_counts_after_a_reopening(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "skip")
    chosen = await stored(database)
    await close_and_reopen(database, board_id)

    assert await state_of(database, account_id, posting_id) == "skipped"
    assert await decide(database, account_id, posting_id, "skip") == "skipped"
    assert await stored(database) == chosen


async def test_only_a_reopening_moves_the_moment_and_each_one_asks_again(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await refresh(database, board_id, listing("1"))
    assert await reopened_at(database) is None
    await refresh(database, board_id, listing())
    await refresh(database, board_id, listing())
    assert await reopened_at(database) is None

    moments: list[datetime] = []
    for _ in range(2):
        await close_and_reopen(database, board_id)
        assert await state_of(database, account_id, posting_id) == "undecided"
        assert await decide(database, account_id, posting_id, "apply") == "will_apply"
        moment = await reopened_at(database)
        assert moment is not None
        moments.append(moment)
        await refresh(database, board_id, listing("1"))
        assert await reopened_at(database) == moment
        await refresh(database, board_id, listing())
        assert await reopened_at(database) == moment
        await refresh(database, board_id, listing("1"))

    assert moments[0] < moments[1]


async def test_a_reopening_asks_only_those_who_said_yes_before_it(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    later_id = await add_account(database, "later@example.com")
    await decide(database, account_id, posting_id, "apply")
    await close_and_reopen(database, board_id)
    await decide(database, later_id, posting_id, "apply")

    assert await state_of(database, account_id, posting_id) == "undecided"
    assert await state_of(database, later_id, posting_id) == "will_apply"


@pytest.mark.parametrize("other", ["another job", "another account"])
async def test_a_new_yes_after_a_reopening_is_kept_whatever_else_was_decided(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID, other: str
) -> None:
    await decide(database, account_id, posting_id, "apply")
    await close_and_reopen(database, board_id)
    if other == "another account":
        somebody = await add_account(database, "later@example.com")
        await decide(database, somebody, posting_id, "apply")
    else:
        await refresh(database, board_id, listing("1", "2"))
        async with database.unit_of_work() as session:
            second_id = (
                await session.scalars(
                    select(JobPostingRecord.id).where(JobPostingRecord.id != posting_id)
                )
            ).one()
        await decide(database, account_id, second_id, "skip")

    assert await decide(database, account_id, posting_id, "apply") == "will_apply"
    assert await state_of(database, account_id, posting_id) == "will_apply"


async def test_a_yes_at_the_very_moment_of_the_reopening_is_asked_again(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "apply")
    await close_and_reopen(database, board_id)
    async with database.unit_of_work() as session:
        moment = select(JobPostingRecord.reopened_at).scalar_subquery()
        await session.execute(update(JobDecisionRecord).values(decided_at=moment))

    assert await state_of(database, account_id, posting_id) == "undecided"


async def test_a_yes_given_before_the_closing_is_saved_does_not_outlive_the_reopening(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    closing, reopening = (
        await read_places_and_experience(listing()),
        await read_places_and_experience(listing("1")),
    )
    async with database.unit_of_work() as session:
        closing_read = await start_board_read(session, board_id)
    async with database.unit_of_work() as session:
        reopening_read = await start_board_read(session, board_id)
    assert await decide(database, account_id, posting_id, "apply") == "will_apply"
    async with database.unit_of_work() as session:
        await save_listing(session, closing_read, closing)
    async with database.unit_of_work() as session:
        await save_listing(session, reopening_read, reopening)

    assert await state_of(database, account_id, posting_id) == "undecided"


async def test_a_yes_given_while_the_reopening_waits_for_the_closing_is_asked_again(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    closing, reopening = (
        await read_places_and_experience(listing()),
        await read_places_and_experience(listing("1")),
    )
    async with database.unit_of_work() as session:
        closing_read = await start_board_read(session, board_id)
    async with database.unit_of_work() as session:
        reopening_read = await start_board_read(session, board_id)

    async def save_reopening() -> None:
        async with database.unit_of_work() as session:
            await save_listing(session, reopening_read, reopening)

    async with database.unit_of_work() as session:
        await save_listing(session, closing_read, closing)
        saving = asyncio.create_task(save_reopening())
        await eventually(lambda: is_blocked_on_a_lock(database))
        assert await decide(database, account_id, posting_id, "apply") == "will_apply"
    await saving

    assert await state_of(database, account_id, posting_id) == "undecided"


async def test_a_yes_still_uncommitted_when_the_job_reopens_is_asked_again(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await record_decision(session, account_id, posting_id, "apply")
        async with asyncio.timeout(3):
            await close_and_reopen(database, board_id)

    assert await state_of(database, account_id, posting_id) == "undecided"


async def test_a_job_is_closed_to_a_choice_until_its_reopening_is_saved(
    database: Database, account_id: UUID, board_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "apply")
    chosen = await stored(database)
    await refresh(database, board_id, listing())
    listing_with_readings = await read_places_and_experience(listing("1"))

    async with database.unit_of_work() as session:
        await save_listing(
            session, await start_board_read(session, board_id), listing_with_readings
        )
        async with asyncio.timeout(3):
            assert await decide(database, account_id, posting_id, "apply") == "closed"

    assert await stored(database) == chosen
    assert await state_of(database, account_id, posting_id) == "undecided"


@pytest.mark.parametrize("action", ["apply", "skip", "undo"])
async def test_an_unknown_job_is_refused(
    database: Database, account_id: UUID, action: DecisionAction
) -> None:
    with pytest.raises(JobNotFoundError):
        await decide(database, account_id, uuid4(), action)
    assert await stored(database) == {}


async def test_the_database_refuses_an_unknown_decision(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    with pytest.raises(IntegrityError, match="ck_job_decisions_known_decision"):
        async with database.unit_of_work() as session:
            session.add(
                JobDecisionRecord(account_id=account_id, posting_id=posting_id, decision="maybe")
            )


async def test_an_account_sees_and_changes_only_its_own_choice(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await decide(database, account_id, posting_id, "apply")
    mine = (await stored(database))[account_id]

    assert await state_of(database, other_id, posting_id) == "undecided"
    assert await decide(database, other_id, posting_id, "undo") == "undecided"
    assert await decide(database, other_id, posting_id, "skip") == "skipped"

    assert (await stored(database))[account_id] == mine
    assert await state_of(database, account_id, posting_id) == "will_apply"


async def test_deleting_an_account_removes_only_its_choices(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await decide(database, account_id, posting_id, "apply")
    await decide(database, other_id, posting_id, "skip")

    await delete_account(database, account_id)

    assert set(await stored(database)) == {other_id}
    with pytest.raises(AccountNotFoundError):
        await decide(database, account_id, posting_id, "apply")


@pytest.mark.parametrize("action", ["apply", "undo"])
async def test_a_choice_made_while_the_account_is_being_deleted_is_refused(
    database: Database, account_id: UUID, posting_id: UUID, action: DecisionAction
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))
        deciding = asyncio.create_task(decide(database, account_id, posting_id, action))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(AccountNotFoundError):
        await deciding
    assert await stored(database) == {}


async def test_a_deletion_waits_for_a_choice_being_made(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await record_decision(session, account_id, posting_id, "apply")
        deleting = asyncio.create_task(delete_account(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))

    await deleting
    assert await stored(database) == {}


AFTER: dict[DecisionAction, JobState] = {
    "apply": "will_apply",
    "skip": "skipped",
    "undo": "undecided",
}


async def act(
    session: AsyncSession, account_id: UUID, posting_id: UUID, action: DecisionAction
) -> JobState:
    if action == "undo":
        return await undo_decision(session, account_id, posting_id)
    return await record_decision(session, account_id, posting_id, action)


@pytest.mark.parametrize("before", [None, "apply", "skip"])
@pytest.mark.parametrize("actions", list(product(AFTER, repeat=2)), ids="-then-".join)
async def test_two_tabs_take_turns_and_the_later_one_wins(
    database: Database,
    account_id: UUID,
    posting_id: UUID,
    before: DecisionAction | None,
    actions: tuple[DecisionAction, DecisionAction],
) -> None:
    earlier, later = actions
    if before:
        await decide(database, account_id, posting_id, before)

    async with database.unit_of_work() as session:
        assert await act(session, account_id, posting_id, earlier) == AFTER[earlier]
        second = asyncio.create_task(decide(database, account_id, posting_id, later))
        await eventually(lambda: is_blocked_on_a_lock(database))

    assert await second == AFTER[later]
    assert await state_of(database, account_id, posting_id) == AFTER[later]


async def test_a_choice_written_later_is_never_timed_earlier(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(select(func.now()))
        await decide(database, account_id, posting_id, "apply")
        _, replaced_time = (await stored(database))[account_id]
        await record_decision(session, account_id, posting_id, "skip")

    _, decided_at = (await stored(database))[account_id]
    assert decided_at > replaced_time


CLOSING: Final = "UPDATE job_postings SET closed_at = now()"
REOPENING: Final = "UPDATE job_postings SET reopened_at = clock_timestamp()"


@contextmanager
def changing_before_the_write(database: Database, change: LiteralString) -> Generator[None]:
    url = database.engine.url.set(drivername="postgresql").render_as_string(hide_password=False)

    def apply_change(
        connection: Connection, cursor: object, statement: str, *unused: object
    ) -> None:
        if statement.startswith("INSERT INTO job_decisions"):
            with psycopg.connect(url) as other:
                other.execute(change)

    event.listen(database.engine.sync_engine, "before_cursor_execute", apply_change)
    try:
        yield
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", apply_change)


@pytest.mark.parametrize("before", [None, "skip", "apply"])
async def test_a_job_that_closes_while_apply_is_written_stores_nothing(
    database: Database,
    account_id: UUID,
    posting_id: UUID,
    before: DecisionAction | None,
) -> None:
    if before:
        await decide(database, account_id, posting_id, before)
    unchanged = await stored(database)

    with changing_before_the_write(database, CLOSING):
        assert await decide(database, account_id, posting_id, "apply") == "closed"

    assert await stored(database) == unchanged


async def test_a_job_that_closes_while_skip_is_written_keeps_the_skip(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    with changing_before_the_write(database, CLOSING):
        assert await decide(database, account_id, posting_id, "skip") == "closed"

    assert (await stored(database))[account_id][0] == "skip"


async def test_a_yes_written_just_after_the_job_reopens_replaces_the_old_one(
    database: Database, account_id: UUID, posting_id: UUID
) -> None:
    await decide(database, account_id, posting_id, "apply")
    _, old_time = (await stored(database))[account_id]

    with changing_before_the_write(database, REOPENING):
        assert await decide(database, account_id, posting_id, "apply") == "will_apply"

    _, decided_at = (await stored(database))[account_id]
    assert decided_at > old_time


@contextmanager
def failing_after_a_write(database: Database) -> Generator[None]:
    def fail(connection: Connection, cursor: object, statement: str, *unused: object) -> None:
        if statement.startswith(("INSERT INTO job_decisions", "DELETE FROM job_decisions")):
            raise psycopg.OperationalError("the connection was lost")

    event.listen(database.engine.sync_engine, "after_cursor_execute", fail)
    try:
        yield
    finally:
        event.remove(database.engine.sync_engine, "after_cursor_execute", fail)


@pytest.mark.parametrize("action", ["skip", "undo"])
async def test_a_database_failure_half_way_leaves_the_old_choice(
    database: Database,
    account_id: UUID,
    posting_id: UUID,
    action: DecisionAction,
) -> None:
    await decide(database, account_id, posting_id, "apply")
    before = await stored(database)

    with failing_after_a_write(database), pytest.raises(OperationalError):
        await decide(database, account_id, posting_id, action)

    assert await stored(database) == before


@pytest.mark.parametrize("found", [listing(), listing("1", title="Head gardener")])
@pytest.mark.parametrize("action", ["apply", "skip", "undo"])
async def test_a_choice_does_not_wait_for_a_refresh_that_is_saving(
    database: Database,
    account_id: UUID,
    board_id: UUID,
    found: BoardListing,
    action: DecisionAction,
) -> None:
    posting_id = await only_posting(database)
    listing_with_readings = await read_places_and_experience(found)
    async with database.unit_of_work() as session:
        await save_listing(
            session, await start_board_read(session, board_id), listing_with_readings
        )
        async with asyncio.timeout(3):
            assert await decide(database, account_id, posting_id, action) == AFTER[action]

    closed = not found.postings
    assert await state_of(database, account_id, posting_id) == (
        "closed" if closed else AFTER[action]
    )


@pytest.mark.parametrize("found", [listing(), listing("1", title="Head gardener")])
async def test_a_refresh_does_not_wait_for_a_choice_that_is_being_made(
    database: Database,
    account_id: UUID,
    board_id: UUID,
    posting_id: UUID,
    found: BoardListing,
) -> None:
    async with database.unit_of_work() as session:
        await record_decision(session, account_id, posting_id, "apply")
        async with asyncio.timeout(3):
            await refresh(database, board_id, found)

    assert await state_of(database, account_id, posting_id) == (
        "will_apply" if found.postings else "closed"
    )


@pytest.fixture
async def copies(database: Database, board_id: UUID) -> list[UUID]:
    await refresh(database, board_id, listing("1", "2", "3"))
    async with database.unit_of_work() as session:
        ids = list(
            await session.scalars(
                select(JobPostingRecord.id).order_by(JobPostingRecord.external_id)
            )
        )
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id.in_(ids[:2]))
            .values(same_job_id=ids[0])
        )
    return ids


async def test_a_skip_counts_for_every_copy_and_no_other_job(
    database: Database, account_id: UUID, copies: list[UUID]
) -> None:
    await decide(database, account_id, copies[0], "skip")

    states = [await state_of(database, account_id, posting_id) for posting_id in copies]
    assert states == ["skipped", "skipped", "undecided"]

    assert await decide(database, account_id, copies[1], "undo") == "undecided"
    assert await state_of(database, account_id, copies[0]) == "undecided"


async def test_a_yes_moves_from_one_copy_to_another_and_is_never_kept_twice(
    database: Database, account_id: UUID, copies: list[UUID]
) -> None:
    await decide(database, account_id, copies[2], "apply")
    await decide(database, account_id, copies[0], "apply")
    assert await state_of(database, account_id, copies[1]) == "undecided"

    assert await decide(database, account_id, copies[1], "apply") == "will_apply"

    states = [await state_of(database, account_id, posting_id) for posting_id in copies]
    assert states == ["undecided", "will_apply", "will_apply"]


async def test_a_yes_to_a_closed_copy_leaves_the_earlier_choice(
    database: Database, account_id: UUID, board_id: UUID, copies: list[UUID]
) -> None:
    await decide(database, account_id, copies[0], "apply")
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobPostingRecord)
            .where(JobPostingRecord.id == copies[1])
            .values(closed_at=func.now())
        )

    assert await decide(database, account_id, copies[1], "apply") == "closed"
    assert await state_of(database, account_id, copies[0]) == "will_apply"


async def test_the_later_of_two_choices_counts_when_postings_turn_out_to_be_one_job(
    database: Database, account_id: UUID, copies: list[UUID]
) -> None:
    await decide(database, account_id, copies[2], "skip")
    await decide(database, account_id, copies[0], "apply")
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(same_job_id=copies[0]))

    assert await state_of(database, account_id, copies[0]) == "will_apply"
    assert await state_of(database, account_id, copies[1]) == "undecided"


async def test_two_copies_chosen_at_once_leave_one_choice(
    database: Database, account_id: UUID, copies: list[UUID]
) -> None:
    async with database.unit_of_work() as session:
        await record_decision(session, account_id, copies[0], "apply")
        second = asyncio.create_task(decide(database, account_id, copies[1], "apply"))
        await eventually(lambda: is_blocked_on_a_lock(database))
    assert await second == "will_apply"

    assert await state_of(database, account_id, copies[0]) == "undecided"
