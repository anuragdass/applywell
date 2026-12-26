import asyncio
import tracemalloc
from collections.abc import Sequence

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.connection import Database
from applywell.db.job_postings import (
    JobBoardExistsError,
    add_job_board,
    claim_board_refresh,
    due_board_ids,
    require_unstored_job_board,
    save_listing,
    start_board_read,
    store_starter_boards,
)
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import BoardRead, JobBoard, JobBoardAddress, RefreshSummary
from applywell.schemas.jobs import BoardListing, JobPosting
from applywell.schemas.starter_companies import StarterCompany
from tests.conftest import count_blocked_on_a_lock, eventually, is_blocked_on_a_lock


async def add(database: Database, address: JobBoardAddress) -> JobBoard:
    async with database.unit_of_work() as session:
        return await add_job_board(session, address)


async def require_unstored(database: Database, address: JobBoardAddress) -> None:
    async with database.unit_of_work() as session:
        await require_unstored_job_board(session, address)


async def start(database: Database, board: JobBoard) -> BoardRead:
    async with database.unit_of_work() as session:
        return await start_board_read(session, board.id)


async def save(database: Database, read: BoardRead, listing: BoardListing) -> RefreshSummary:
    async with database.unit_of_work() as session:
        return await save_listing(session, read, listing)


def listing(*external_ids: str, description: str = "Grow things.") -> BoardListing:
    return BoardListing(
        postings=tuple(
            JobPosting(
                platform="greenhouse",
                board="example-orchard",
                external_id=external_id,
                company=None,
                title="Gardener",
                locations=(),
                workplace=None,
                description=f"{external_id} {description}",
                url=f"https://jobs.example.com/{external_id}",
                published_at=None,
                updated_at=None,
            )
            for external_id in external_ids
        ),
        rejected=(),
    )


ORCHARD = JobBoardAddress(platform="greenhouse", name="example-orchard")


@pytest.mark.parametrize(
    "address",
    [ORCHARD, JobBoardAddress(platform="lever", name="example-orchard", region="eu")],
    ids=["no region", "region"],
)
async def test_a_board_is_stored_once(database: Database, address: JobBoardAddress) -> None:
    await add(database, address)

    with pytest.raises(JobBoardExistsError):
        await require_unstored(database, address)
    with pytest.raises(JobBoardExistsError):
        await add(database, address)


async def test_platform_region_and_name_together_tell_boards_apart(database: Database) -> None:
    addresses = [
        ORCHARD,
        JobBoardAddress(platform="ashby", name="example-orchard"),
        JobBoardAddress(platform="lever", name="example-orchard", region="eu"),
        JobBoardAddress(platform="lever", name="example-orchard", region="global"),
    ]

    boards = []
    for address in addresses:
        await require_unstored(database, address)
        boards.append(await add(database, address))

    assert len({board.id for board in boards}) == len(addresses)


def test_only_a_lever_board_has_a_region() -> None:
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="lever", name="example-orchard")
    with pytest.raises(ValidationError):
        JobBoardAddress(platform="ashby", name="example-orchard", region="eu")


@pytest.mark.parametrize(
    ("platform", "region", "constraint"),
    [
        ("workday", None, "known_platform"),
        ("lever", "us", "known_region"),
        ("lever", None, "region_only_lever"),
        ("ashby", "eu", "region_only_lever"),
    ],
)
async def test_the_database_refuses_an_impossible_board(
    database: Database, platform: str, region: str | None, constraint: str
) -> None:
    with pytest.raises(IntegrityError, match=constraint):
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO job_boards (platform, name, region) "
                    "VALUES (:platform, 'x', :region)"
                ),
                {"platform": platform, "region": region},
            )


async def test_a_save_waits_for_an_unfinished_save_of_the_same_board(database: Database) -> None:
    board = await add(database, ORCHARD)
    older = await start(database, board)
    newer = await start(database, board)

    async with database.unit_of_work() as session:
        await save_listing(session, older, listing("leaving", "staying"))
        second = asyncio.create_task(save(database, newer, listing("staying", "arriving")))
        done, _ = await asyncio.wait({second}, timeout=0.5)
        assert not done

    assert await second == RefreshSummary(new=1, closed=1, rejected=0)
    async with database.unit_of_work() as session:
        still_open = await session.scalars(
            select(JobPostingRecord.external_id).where(JobPostingRecord.closed_at.is_(None))
        )
        assert set(still_open) == {"staying", "arriving"}


async def test_an_older_save_waiting_for_a_newer_one_is_dropped(database: Database) -> None:
    board = await add(database, ORCHARD)
    older = await start(database, board)
    newer = await start(database, board)

    async with database.unit_of_work() as session:
        await save_listing(session, newer, listing("current"))
        second = asyncio.create_task(save(database, older, listing("stale")))
        done, _ = await asyncio.wait({second}, timeout=0.5)
        assert not done

    assert await second == RefreshSummary(rejected=0, superseded=True)
    async with database.unit_of_work() as session:
        assert set(await session.scalars(select(JobPostingRecord.external_id))) == {"current"}


async def test_a_very_large_board_is_saved_in_bounded_memory(database: Database) -> None:
    board = await add(database, ORCHARD)
    large = listing(*(str(number) for number in range(20_000)), description="x" * 1000)
    read = await start(database, board)

    tracemalloc.start()
    try:
        first = await save(database, read, large)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    again = await save(database, await start(database, board), large)
    emptied = await save(database, await start(database, board), listing())

    assert first == RefreshSummary(new=20_000, rejected=0)
    assert again == RefreshSummary(rejected=0)
    assert emptied == RefreshSummary(closed=20_000, rejected=0)
    assert peak < 20_000_000
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(JobPostingRecord.id))) == 20_000


def starter(company: str, address: JobBoardAddress) -> StarterCompany:
    return StarterCompany(company=company, address=address, markets=("us",))


STARTERS = (
    starter("Example Orchard", ORCHARD),
    starter(
        "Example Grove",
        JobBoardAddress(platform="lever", name="Example-Orchard", region="eu"),
    ),
    starter("Example Meadow", JobBoardAddress(platform="ashby", name="example meadow")),
)


async def store_starters(database: Database, *companies: StarterCompany) -> int:
    async with database.unit_of_work() as session:
        return await store_starter_boards(session, companies or STARTERS)


async def board_rows(database: Database) -> list[JobBoardRecord]:
    async with database.unit_of_work() as session:
        rows = await session.scalars(select(JobBoardRecord).order_by(JobBoardRecord.platform))
        return list(rows)


async def row_versions(database: Database) -> set[tuple[str, str]]:
    async with database.unit_of_work() as session:
        rows = await session.execute(text("SELECT ctid::text, xmin::text FROM job_boards"))
        return {(place, writer) for place, writer in rows}


async def test_missing_starter_boards_are_stored_with_their_names_and_due(
    database: Database,
) -> None:
    assert await store_starters(database) == 3

    rows = await board_rows(database)
    assert [(row.platform, row.region, row.name, row.company) for row in rows] == [
        ("ashby", None, "example meadow", "Example Meadow"),
        ("greenhouse", None, "example-orchard", "Example Orchard"),
        ("lever", "eu", "Example-Orchard", "Example Grove"),
    ]
    async with database.unit_of_work() as session:
        assert len(await due_board_ids(session, 10)) == 3


async def test_storing_the_same_starter_boards_again_writes_no_row(database: Database) -> None:
    await store_starters(database)
    before = await row_versions(database)

    assert await store_starters(database) == 0
    assert await row_versions(database) == before


async def test_a_stored_board_without_a_name_gets_one_and_keeps_the_rest(
    database: Database,
) -> None:
    board = await add(database, ORCHARD)
    read = await start(database, board)
    await save(database, read, listing("1"))
    async with database.unit_of_work() as session:
        claim = await claim_board_refresh(session, board.id, 300)
    assert claim is not None

    assert await store_starters(database) == 3

    rows = {row.platform: row for row in await board_rows(database)}
    kept = rows["greenhouse"]
    assert (kept.id, kept.company) == (board.id, "Example Orchard")
    assert (kept.next_refresh_at, kept.unfinished_claims) == (claim.leased_until, 1)
    assert kept.last_succeeded_at == read.started_at


async def test_a_stored_name_is_never_replaced(database: Database) -> None:
    await store_starters(database, starter("Orchard of Old", ORCHARD))

    assert await store_starters(database) == 2

    names = {row.platform: row.company for row in await board_rows(database)}
    assert names["greenhouse"] == "Orchard of Old"


async def test_a_lever_board_in_the_other_region_is_another_board(database: Database) -> None:
    elsewhere = JobBoardAddress(platform="lever", name="Example-Orchard", region="global")
    await store_starters(database, starter("Example Elsewhere", elsewhere))

    assert await store_starters(database) == 3

    rows = await board_rows(database)
    assert {(row.region, row.company) for row in rows if row.platform == "lever"} == {
        ("global", "Example Elsewhere"),
        ("eu", "Example Grove"),
    }


async def test_complete_boards_are_not_locked_by_storing_them_again(database: Database) -> None:
    await store_starters(database)

    async with database.unit_of_work() as session:
        await session.execute(select(JobBoardRecord).with_for_update())
        async with asyncio.timeout(5):
            assert await store_starters(database) == 0


async def test_two_stores_at_once_leave_each_board_once(database: Database) -> None:
    async with database.unit_of_work() as session:
        assert await store_starter_boards(session, STARTERS) == 3
        second = asyncio.create_task(store_starters(database, *reversed(STARTERS)))
        await eventually(lambda: is_blocked_on_a_lock(database))

    assert await second == 0
    assert len(await board_rows(database)) == 3


async def store_by_nested_loop(database: Database, companies: Sequence[StarterCompany]) -> int:
    async with database.unit_of_work() as session:
        # Only this plan hands the rows to the insert in the order the caller listed them.
        await session.execute(text("SET LOCAL enable_hashjoin = off"))
        await session.execute(text("SET LOCAL enable_mergejoin = off"))
        return await store_starter_boards(session, companies)


async def test_two_stores_given_opposite_orders_do_not_deadlock(database: Database) -> None:
    by_identity = (STARTERS[2], STARTERS[0], STARTERS[1])

    async def both_blocked() -> bool:
        return await count_blocked_on_a_lock(database) == 2

    async with AsyncSession(database.engine) as session:
        await add_job_board(session, ORCHARD)
        stores = [
            asyncio.create_task(store_by_nested_loop(database, companies))
            for companies in (by_identity, by_identity[::-1])
        ]
        await eventually(both_blocked)
        await session.rollback()

    assert sorted(await asyncio.gather(*stores)) == [0, 3]


async def test_a_board_cannot_have_an_empty_name(database: Database) -> None:
    await add(database, ORCHARD)

    with pytest.raises(IntegrityError, match="company_named"):
        async with database.unit_of_work() as session:
            await session.execute(update(JobBoardRecord).values(company=""))


@pytest.mark.parametrize("markets", ["{uk}", "{us,uk}", "{NULL}"])
async def test_the_database_refuses_an_unknown_market(database: Database, markets: str) -> None:
    board = await add(database, ORCHARD)
    await save(database, await start(database, board), listing("1"))

    with pytest.raises(IntegrityError, match="known_markets"):
        async with database.unit_of_work() as session:
            await session.execute(
                text("UPDATE job_postings SET markets = CAST(:markets AS text[])"),
                {"markets": markets},
            )
