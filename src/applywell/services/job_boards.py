from uuid import UUID

import httpx2

from applywell.clients.ashby import AshbyClient
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import JobFeedError
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import record_read_failure, save_listing, start_board_read
from applywell.schemas.job_boards import JobBoard, RefreshSummary
from applywell.schemas.jobs import BoardListing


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


async def _list_jobs(board: JobBoard, http: httpx2.AsyncClient, settings: Settings) -> BoardListing:
    if board.region is not None:
        return await LeverClient(http, settings).list_jobs(board.name, region=board.region)
    client = GreenhouseClient if board.platform == "greenhouse" else AshbyClient
    return await client(http, settings).list_jobs(board.name)
