from uuid import UUID

import httpx2

from applywell.clients.ashby import AshbyClient
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import JobFeedError
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import (
    add_job_board,
    record_read_failure,
    require_unstored_job_board,
    save_listing,
    start_board_read,
)
from applywell.schemas.job_boards import JobBoard, JobBoardAddress, RefreshSummary
from applywell.schemas.jobs import BoardListing
from applywell.services.job_board_links import job_board_address


async def add_job_board_from_link(
    link: str, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> JobBoard:
    address = job_board_address(link)
    async with database.unit_of_work() as session:
        await require_unstored_job_board(session, address)
    listing = await _list_jobs(address, http, settings)
    async with database.unit_of_work() as session:
        board = await add_job_board(session, address)
        await save_listing(session, await start_board_read(session, board.id), listing)
    return board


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
    async with database.unit_of_work() as session:
        return await save_listing(session, read, listing)


async def _list_jobs(
    board: JobBoardAddress, http: httpx2.AsyncClient, settings: Settings
) -> BoardListing:
    if board.region is not None:
        return await LeverClient(http, settings).list_jobs(board.name, region=board.region)
    client = GreenhouseClient if board.platform == "greenhouse" else AshbyClient
    return await client(http, settings).list_jobs(board.name)
