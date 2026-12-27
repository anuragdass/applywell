from collections.abc import Mapping
from uuid import UUID

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.clients.ashby import AshbyClient
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import JobFeedError
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import (
    add_job_board,
    lock_job_board,
    record_read_failure,
    require_unstored_job_board,
    save_listing,
    start_board_read,
    store_starter_boards,
)
from applywell.db.skill_matches import mark_postings_changed
from applywell.schemas.job_boards import (
    BoardRead,
    JobBoard,
    JobBoardAddress,
    ReadListing,
    RefreshSummary,
)
from applywell.schemas.jobs import BoardListing
from applywell.services.job_board_links import job_board_address
from applywell.services.listing_grouping import find_same_jobs, sketch_listing
from applywell.services.listing_reading import read_places_and_experience
from applywell.services.same_job import Sketch
from applywell.services.starter_companies import starter_companies


async def add_job_board_from_link(
    link: str, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> JobBoard:
    address = job_board_address(link)
    async with database.unit_of_work() as session:
        await require_unstored_job_board(session, address)
    listing_with_readings = await read_places_and_experience(
        await _list_jobs(address, http, settings)
    )
    sketches = await sketch_listing(listing_with_readings)
    async with database.unit_of_work() as session:
        board = await add_job_board(session, address)
        read = await start_board_read(session, board.id)
        await _save(session, read, listing_with_readings, sketches, settings)
    return board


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
        listing = await _list_jobs(read.board, http, settings)
    except JobFeedError as error:
        async with database.unit_of_work() as session:
            await record_read_failure(session, read, error.code)
        raise
    listing_with_readings = await read_places_and_experience(listing)
    sketches = await sketch_listing(listing_with_readings)
    async with database.unit_of_work() as session:
        return await _save(session, read, listing_with_readings, sketches, settings)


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
    return summary


async def _list_jobs(
    board: JobBoardAddress, http: httpx2.AsyncClient, settings: Settings
) -> BoardListing:
    if board.region is not None:
        return await LeverClient(http, settings).list_jobs(board.name, region=board.region)
    client = GreenhouseClient if board.platform == "greenhouse" else AshbyClient
    return await client(http, settings).list_jobs(board.name)
