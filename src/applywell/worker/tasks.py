import logging
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.job_feed import JobFeedError
from applywell.db.account_links import delete_expired_links
from applywell.db.account_sessions import delete_expired_sessions
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.events import prune_events as delete_old_events
from applywell.db.events import send_heartbeat
from applywell.db.job_postings import claim_board_refresh, due_board_ids
from applywell.schemas.job_boards import BoardClaim
from applywell.schemas.jobs import FeedFailure
from applywell.services.board_refresh import (
    abandon_refresh,
    give_up_if_interrupted,
    refresh_claimed_board,
)
from applywell.services.job_boards import add_starter_boards
from applywell.worker.queues import SLOW_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker

HEARTBEAT_TASK = "applywell.heartbeat"
PRUNE_EVENTS_TASK = "applywell.prune_events"
PRUNE_SESSIONS_TASK = "applywell.prune_sessions"
SWEEP_BOARDS_TASK = "applywell.sweep_boards"
REFRESH_BOARD_TASK = "applywell.refresh_board"

logger = logging.getLogger(__name__)
cleanup_task = partial(
    shared_task,
    autoretry_for=DATABASE_UNAVAILABLE,
    retry_backoff=True,
    retry_jitter=True,
)


async def _send_heartbeat(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await send_heartbeat(session)


async def _prune_events(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await delete_old_events(session, runtime.settings.events_retention_count)


async def _prune_sessions(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await delete_expired_sessions(session)
    async with runtime.database.unit_of_work() as session:
        await delete_expired_links(session)


async def _claim_board(board_id: UUID, runtime: WorkerRuntime) -> BoardClaim | None:
    lease_seconds = runtime.settings.board_refresh_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_board_refresh(session, board_id, lease_seconds)


async def _refresh_board(claim: BoardClaim, runtime: WorkerRuntime) -> None:
    await refresh_claimed_board(
        claim, database=runtime.database, http=runtime.http, settings=runtime.settings
    )


async def _give_up_if_interrupted(claim: BoardClaim, runtime: WorkerRuntime) -> bool:
    return await give_up_if_interrupted(claim, database=runtime.database, settings=runtime.settings)


async def _abandon_board(claim: BoardClaim, failure: FeedFailure, runtime: WorkerRuntime) -> None:
    await abandon_refresh(claim, failure, database=runtime.database, settings=runtime.settings)


async def _queue_due_boards(runtime: WorkerRuntime) -> None:
    waiting = waiting_messages(refresh_board.app, SLOW_QUEUE)
    if waiting >= runtime.settings.board_sweep_limit:
        logger.warning("Due job boards not queued, %d slow tasks are already waiting", waiting)
        return
    async with runtime.database.unit_of_work() as session:
        board_ids = await due_board_ids(session, runtime.settings.board_sweep_limit)
    for board_id in board_ids:
        refresh_board.apply_async(
            (str(board_id),), expires=runtime.settings.board_sweep_interval_seconds
        )


async def _store_starter_boards(runtime: WorkerRuntime) -> None:
    added = await add_starter_boards(database=runtime.database, settings=runtime.settings)
    if added:
        logger.info("Starter companies stored or named: %d", added)


@shared_task(name=HEARTBEAT_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def heartbeat() -> None:
    try:
        run_in_worker(_send_heartbeat)
    except DATABASE_UNAVAILABLE as error:
        # Celery reports expected errors at INFO, which a quieter LOG_LEVEL would hide.
        logger.warning("Heartbeat not sent, the database is unreachable (%s)", type(error).__name__)
        raise


@cleanup_task(name=PRUNE_EVENTS_TASK)
def prune_events() -> None:
    run_in_worker(_prune_events)


@cleanup_task(name=PRUNE_SESSIONS_TASK)
def prune_sessions() -> None:
    run_in_worker(_prune_sessions)


@shared_task(name=SWEEP_BOARDS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_boards() -> None:
    try:
        run_in_worker(_queue_due_boards)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due job boards not read, the database is unreachable (%s)", type(error).__name__
        )
        raise
    # Last, so that a failure here cannot keep due boards from being read.
    try:
        run_in_worker(_store_starter_boards)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Starter companies not stored, the database did not complete the work (%s)",
            type(error).__name__,
        )
        raise


def _refresh_if_due(board_id: UUID) -> None:
    claim = run_in_worker(partial(_claim_board, board_id))
    if claim is None:
        return
    if run_in_worker(partial(_give_up_if_interrupted, claim)):
        logger.warning("Job board %s not read (read_interrupted)", claim.board_id)
        return
    try:
        run_slow_in_worker(partial(_refresh_board, claim))
    except JobFeedError as error:
        logger.warning("Job board %s not read (%s)", claim.board_id, error.code)
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_abandon_board, claim, "read_timed_out"))
        raise


@shared_task(name=REFRESH_BOARD_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def refresh_board(board_id: str) -> None:
    identifier = UUID(board_id)
    try:
        _refresh_if_due(identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Job board %s not refreshed, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
