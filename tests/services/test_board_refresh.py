import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import timedelta
from uuid import UUID, uuid7

import httpx2
import pytest
from sqlalchemy import delete, func, select, update

from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardRefusedError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobFeedError,
)
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import claim_board_refresh, due_board_ids
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import BoardClaim, JobBoardAddress
from applywell.services.board_refresh import (
    abandon_refresh,
    give_up_if_interrupted,
    refresh_claimed_board,
)
from tests.clients.workday_site import CHALLENGE, WorkdaySite
from tests.clients.workday_site import ORCHARD as WORKDAY_ORCHARD
from tests.conftest import database_time
from tests.job_feeds import greenhouse_job
from tests.services.test_job_boards import (
    Respond,
    add,
    answer,
    feed,
    open_ids,
    stored_board,
)

LEASE_SECONDS = 300


async def set_due(database: Database, board_id: UUID, from_now: timedelta) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobBoardRecord)
            .where(JobBoardRecord.id == board_id)
            .values(next_refresh_at=func.clock_timestamp() + from_now)
        )


async def claim(database: Database, board_id: UUID) -> BoardClaim | None:
    async with database.unit_of_work() as session:
        return await claim_board_refresh(session, board_id, LEASE_SECONDS)


async def claimed(database: Database, board_id: UUID) -> BoardClaim:
    taken = await claim(database, board_id)
    assert taken is not None
    return taken


async def due(database: Database, limit: int = 100) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await due_board_ids(session, limit))


async def refresh(
    database: Database, settings: Settings, taken: BoardClaim, handler: Respond
) -> None:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        await refresh_claimed_board(taken, database=database, http=http, settings=settings)


async def require_next_read_in(
    database: Database, board_id: UUID, seconds: float, action: Callable[[], Awaitable[None]]
) -> None:
    before = await database_time(database)
    await action()
    after = await database_time(database)
    scheduled = (await stored_board(database, board_id)).next_refresh_at
    wait = timedelta(seconds=seconds)
    assert before + wait <= scheduled <= after + wait


async def test_a_new_board_is_due_at_once(database: Database) -> None:
    board_id = await add(database)

    assert await due(database) == [board_id]


async def test_due_boards_come_longest_overdue_first_up_to_the_limit(database: Database) -> None:
    boards = [
        await add(database, JobBoardAddress(platform="greenhouse", name=f"board-{number}"))
        for number in range(4)
    ]
    for board_id, minutes in zip(boards, (-5, -60, 5, -30), strict=True):
        await set_due(database, board_id, timedelta(minutes=minutes))

    assert await due(database) == [boards[1], boards[3], boards[0]]
    assert await due(database, limit=2) == [boards[1], boards[3]]


async def test_a_claim_leases_a_due_board(database: Database) -> None:
    board_id = await add(database)
    before = await database_time(database)

    taken = await claimed(database, board_id)

    lease = timedelta(seconds=LEASE_SECONDS)
    assert before + lease <= taken.leased_until <= await database_time(database) + lease
    assert (await stored_board(database, board_id)).next_refresh_at == taken.leased_until
    assert await claim(database, board_id) is None
    assert await due(database) == []


async def test_a_board_that_is_not_due_or_is_missing_is_not_claimed(database: Database) -> None:
    board_id = await add(database)
    await set_due(database, board_id, timedelta(minutes=1))
    scheduled = (await stored_board(database, board_id)).next_refresh_at

    assert await claim(database, board_id) is None
    assert await claim(database, uuid7()) is None
    assert (await stored_board(database, board_id)).next_refresh_at == scheduled


async def test_claims_made_at_once_take_a_board_once(database: Database) -> None:
    board_id = await add(database)

    claims = await asyncio.gather(*(claim(database, board_id) for _ in range(10)))

    assert sum(taken is not None for taken in claims) == 1


async def test_a_successful_read_is_scheduled_after_the_refresh_interval(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    await require_next_read_in(
        database,
        board_id,
        settings.board_refresh_interval_seconds,
        lambda: refresh(database, settings, taken, feed(greenhouse_job(1))),
    )

    assert await open_ids(database) == {"1"}


@pytest.mark.parametrize(
    ("handler", "error", "wait"),
    [
        (answer(503), BoardUnavailableError, 900),
        (answer(429, **{"Retry-After": "90"}), BoardUnavailableError, 900),
        (answer(429, **{"Retry-After": "7200"}), BoardUnavailableError, 7200),
        (answer(404), BoardNotFoundError, 14_400),
        (answer(200), FeedResponseInvalidError, 14_400),
    ],
    ids=["unavailable", "short retry after", "long retry after", "not found", "unreadable"],
)
async def test_a_failed_read_is_scheduled_by_its_kind(
    database: Database,
    settings: Settings,
    handler: Respond,
    error: type[JobFeedError],
    wait: int,
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    async def fail() -> None:
        with pytest.raises(error):
            await refresh(database, settings, taken, handler)

    await require_next_read_in(database, board_id, wait, fail)


async def test_a_board_that_was_not_read_to_its_end_goes_on_soon(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database, WORKDAY_ORCHARD)
    taken = await claimed(database, board_id)
    site = WorkdaySite(instead={"R1": httpx2.Response(503)})
    site.add("R2", "R1")

    await require_next_read_in(
        database,
        board_id,
        settings.board_retry_interval_seconds,
        lambda: refresh(database, settings, taken, site),
    )

    assert await open_ids(database) == {"R2"}


async def test_a_security_check_is_not_asked_again_before_the_usual_time(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database, WORKDAY_ORCHARD)
    taken = await claimed(database, board_id)

    async def fail() -> None:
        with pytest.raises(BoardRefusedError):
            await refresh(database, settings, taken, WorkdaySite(instead={"list": CHALLENGE}))

    await require_next_read_in(database, board_id, settings.board_refresh_interval_seconds, fail)

    assert (await stored_board(database, board_id)).last_failure == "board_refused"


async def test_a_board_name_that_cannot_exist_waits_the_refresh_interval(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database, JobBoardAddress(platform="greenhouse", name="with space"))
    taken = await claimed(database, board_id)

    async def fail() -> None:
        with pytest.raises(BoardNameInvalidError):
            await refresh(database, settings, taken, feed())

    await require_next_read_in(database, board_id, settings.board_refresh_interval_seconds, fail)


async def test_an_unexpected_error_leaves_the_lease_to_run_out(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    def crash(request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await refresh(database, settings, taken, crash)

    assert (await stored_board(database, board_id)).next_refresh_at == taken.leased_until


@pytest.mark.parametrize(
    ("handler", "expected"),
    [(feed(), nullcontext()), (answer(503), pytest.raises(BoardUnavailableError))],
    ids=["success", "failure"],
)
async def test_a_run_that_lost_its_lease_leaves_the_newer_schedule(
    database: Database,
    settings: Settings,
    handler: Respond,
    expected: AbstractContextManager[object],
) -> None:
    board_id = await add(database)
    old = await claimed(database, board_id)
    await set_due(database, board_id, timedelta(seconds=-1))
    newer = await claimed(database, board_id)

    with expected:
        await refresh(database, settings, old, handler)

    assert (await stored_board(database, board_id)).next_refresh_at == newer.leased_until


async def test_a_read_that_is_too_slow_is_recorded_and_waits_the_refresh_interval(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    await require_next_read_in(
        database,
        board_id,
        settings.board_refresh_interval_seconds,
        lambda: abandon_refresh(taken, "read_timed_out", database=database, settings=settings),
    )

    board = await stored_board(database, board_id)
    assert board.last_failure == "read_timed_out"
    assert board.last_checked_at is not None
    assert board.last_succeeded_at is None


async def test_giving_up_after_a_lost_lease_changes_nothing(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    old = await claimed(database, board_id)
    await set_due(database, board_id, timedelta(seconds=-1))
    newer = await claimed(database, board_id)

    await abandon_refresh(old, "read_timed_out", database=database, settings=settings)

    board = await stored_board(database, board_id)
    assert board.next_refresh_at == newer.leased_until
    assert board.last_failure is None


async def interrupt(database: Database, board_id: UUID) -> BoardClaim:
    taken = await claimed(database, board_id)
    await set_due(database, board_id, timedelta(seconds=-1))
    return taken


async def test_one_interrupted_read_is_made_again(database: Database, settings: Settings) -> None:
    board_id = await add(database)
    await interrupt(database, board_id)
    second = await claimed(database, board_id)

    assert second.attempt == 2
    assert not await give_up_if_interrupted(second, database=database, settings=settings)
    await refresh(database, settings, second, feed(greenhouse_job(1)))

    board = await stored_board(database, board_id)
    assert (board.unfinished_claims, board.last_failure) == (0, None)


async def test_two_interrupted_reads_in_a_row_are_recorded_and_wait_the_interval(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    for _ in range(2):
        await interrupt(database, board_id)
    third = await claimed(database, board_id)

    async def give_up() -> None:
        assert await give_up_if_interrupted(third, database=database, settings=settings)

    await require_next_read_in(database, board_id, settings.board_refresh_interval_seconds, give_up)

    board = await stored_board(database, board_id)
    assert (board.unfinished_claims, board.last_failure) == (0, "read_interrupted")


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (answer(404), pytest.raises(BoardNotFoundError)),
        (answer(503), pytest.raises(BoardUnavailableError)),
    ],
    ids=["not found", "unavailable"],
)
async def test_a_read_that_fails_is_not_counted_as_interrupted(
    database: Database,
    settings: Settings,
    handler: Respond,
    expected: AbstractContextManager[object],
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    with expected:
        await refresh(database, settings, taken, handler)

    assert (await stored_board(database, board_id)).unfinished_claims == 0


async def test_a_board_removed_during_its_read_ends_quietly(
    database: Database, settings: Settings
) -> None:
    board_id = await add(database)
    taken = await claimed(database, board_id)

    async def remove_then_answer(request: httpx2.Request) -> httpx2.Response:
        async with database.unit_of_work() as session:
            await session.execute(delete(JobBoardRecord).where(JobBoardRecord.id == board_id))
        return httpx2.Response(200, json={"jobs": [greenhouse_job(1)]})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(remove_then_answer)) as http:
        await refresh_claimed_board(taken, database=database, http=http, settings=settings)

    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count()).select_from(JobPostingRecord)) == 0
