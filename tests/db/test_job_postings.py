import asyncio
import tracemalloc

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from applywell.db.connection import Database
from applywell.db.job_postings import (
    JobBoardExistsError,
    add_job_board,
    require_unstored_job_board,
    save_listing,
    start_board_read,
)
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import BoardRead, JobBoard, JobBoardAddress, RefreshSummary
from applywell.schemas.jobs import BoardListing, JobPosting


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


async def test_a_board_cannot_have_an_empty_name(database: Database) -> None:
    await add(database, ORCHARD)

    with pytest.raises(IntegrityError, match="company_named"):
        async with database.unit_of_work() as session:
            await session.execute(update(JobBoardRecord).values(company=""))
