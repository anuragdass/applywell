import httpx2

from applywell.clients.job_feed import BoardUnavailableError, JobFeedError
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.job_postings import (
    JobBoardNotFoundError,
    schedule_board_refresh,
    start_board_read,
)
from applywell.schemas.job_boards import BoardClaim
from applywell.schemas.jobs import FeedFailure
from applywell.services.job_boards import keep_failure, refresh_job_board

# A restart or deploy can interrupt one read; a second in a row points at the board itself.
_READS_BEFORE_GIVING_UP = 2


async def refresh_claimed_board(
    claim: BoardClaim, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> None:
    try:
        summary = await refresh_job_board(
            claim.board_id, database=database, http=http, settings=settings
        )
    except BoardUnavailableError as error:
        wait = max(settings.board_retry_interval_seconds, error.retry_after_seconds or 0)
        await _schedule(claim, wait, database)
        raise
    except JobFeedError:
        await _schedule(claim, settings.board_refresh_interval_seconds, database)
        raise
    except JobBoardNotFoundError:
        return
    wait = (
        settings.board_retry_interval_seconds
        if summary.unfinished
        else settings.board_refresh_interval_seconds
    )
    await _schedule(claim, wait, database)


async def give_up_if_interrupted(
    claim: BoardClaim, *, database: Database, settings: Settings
) -> bool:
    if claim.attempt <= _READS_BEFORE_GIVING_UP:
        return False
    await abandon_refresh(claim, "read_interrupted", database=database, settings=settings)
    return True


async def abandon_refresh(
    claim: BoardClaim, failure: FeedFailure, *, database: Database, settings: Settings
) -> None:
    async with database.unit_of_work() as session:
        interval = settings.board_refresh_interval_seconds
        if await schedule_board_refresh(session, claim, interval):
            read = await start_board_read(session, claim.board_id)
            await keep_failure(session, read, failure)


async def _schedule(claim: BoardClaim, delay_seconds: float, database: Database) -> None:
    async with database.unit_of_work() as session:
        await schedule_board_refresh(session, claim, delay_seconds)
