import asyncio
import threading

import httpx2
import pytest
from pydantic import JsonValue
from sqlalchemy import func, select

from applywell.clients import greenhouse
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import add_job_board
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import JobBoardAddress
from applywell.services.job_boards import refresh_job_board
from tests.job_feeds import greenhouse_job


async def test_a_refresh_cancelled_while_the_feed_is_parsed_stores_nothing(
    database: Database, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with database.unit_of_work() as session:
        address = JobBoardAddress(platform="greenhouse", name="example-orchard")
        board_id = (await add_job_board(session, address)).id
    loop = asyncio.get_running_loop()
    parsing = asyncio.Event()
    release = threading.Event()

    def held(markup: str, *, entity_escaped: bool) -> str:
        loop.call_soon_threadsafe(parsing.set)
        release.wait(5)
        return markup

    monkeypatch.setattr(greenhouse, "html_to_text", held)
    jobs: list[JsonValue] = [greenhouse_job(1), greenhouse_job(2)]
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json={"jobs": jobs}))
    async with httpx2.AsyncClient(transport=transport) as http:
        refresh = asyncio.create_task(
            refresh_job_board(board_id, database=database, http=http, settings=settings)
        )
        async with asyncio.timeout(5):
            await parsing.wait()
        refresh.cancel()
        with pytest.raises(asyncio.CancelledError):
            await refresh
    release.set()

    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(JobPostingRecord.id))) == 0
        board = await session.get_one(JobBoardRecord, board_id)
    assert (board.last_checked_at, board.last_succeeded_at) == (None, None)
