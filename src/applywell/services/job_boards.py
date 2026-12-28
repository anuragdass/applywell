from collections.abc import Mapping
from uuid import UUID

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.clients.ashby import AshbyClient
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import JobFeedError
from applywell.clients.lever import LeverClient, region_of
from applywell.clients.workday import WorkdayClient
from applywell.config import Settings
from applywell.db.added_companies import tell_who_added
from applywell.db.connection import Database
from applywell.db.job_postings import (
    lock_job_board,
    read_open_postings,
    record_read_failure,
    save_listing,
    start_board_read,
    store_starter_boards,
)
from applywell.db.skill_matches import mark_postings_changed
from applywell.schemas.job_boards import (
    BoardRead,
    JobBoard,
    ReadListing,
    RefreshSummary,
)
from applywell.schemas.jobs import BoardListing, FeedFailure
from applywell.services.listing_grouping import find_same_jobs, sketch_listing
from applywell.services.listing_reading import read_listing_details
from applywell.services.same_job import Sketch
from applywell.services.starter_companies import starter_companies


async def add_starter_boards(*, database: Database, settings: Settings) -> int:
    if not settings.starter_companies:
        return 0
    async with database.unit_of_work() as session:
        return await store_starter_boards(session, starter_companies())


async def refresh_job_board(
    board_id: UUID, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> RefreshSummary:
    async with database.unit_of_work() as session:
        read = await start_board_read(session, board_id)
    try:
        listing = await _list_jobs(read.board, database, http, settings)
    except JobFeedError as error:
        async with database.unit_of_work() as session:
            await keep_failure(session, read, error.code)
        raise
    listing_with_readings = await read_listing_details(listing)
    sketches = await sketch_listing(listing_with_readings)
    async with database.unit_of_work() as session:
        summary = await _save(session, read, listing_with_readings, sketches, settings)
    return summary.model_copy(update={"unfinished": listing.unfinished})


async def _save(
    session: AsyncSession,
    read: BoardRead,
    listing: ReadListing,
    sketches: Mapping[str, Sketch],
    settings: Settings,
) -> RefreshSummary:
    # Taken before the stored postings are read, so another save cannot change them meanwhile.
    await lock_job_board(session, read.board.id)
    same_jobs = await find_same_jobs(session, read.board.id, listing, sketches)
    summary = await save_listing(session, read, listing, same_jobs)
    if summary.changes_open_postings:
        await mark_postings_changed(session, settings.skill_match_gather_seconds)
    await tell_who_added(session, read.board.id)
    return summary


async def keep_failure(session: AsyncSession, read: BoardRead, failure: FeedFailure) -> None:
    await record_read_failure(session, read, failure)
    await tell_who_added(session, read.board.id)


async def _list_jobs(
    board: JobBoard, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> BoardListing:
    match board.platform:
        case "greenhouse":
            return await GreenhouseClient(http, settings).list_jobs(board.name)
        case "ashby":
            return await AshbyClient(http, settings).list_jobs(board.name)
        case "lever":
            return await LeverClient(http, settings).list_jobs(board.name, region=region_of(board))
        case "workday":
            async with database.unit_of_work() as session:
                known = await read_open_postings(session, board)
            return await WorkdayClient(http, settings).list_jobs(board, known)
