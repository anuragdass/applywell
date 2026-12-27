import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.posting_readings import claim_posting_reading
from applywell.schemas.requirements import PostingClaim
from applywell.services.posting_choice import choose_postings_to_read
from applywell.services.posting_reading import (
    POSTING_READING_PROBLEMS,
    give_up_if_interrupted,
    read_claimed_posting,
    record_breakage,
    record_overrun,
)
from applywell.worker.model_problems import described
from applywell.worker.queues import POSTING_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker

SWEEP_POSTINGS_TASK = "applywell.sweep_postings"
READ_POSTING_TASK = "applywell.read_posting"

logger = logging.getLogger(__name__)


async def _claim(posting_id: UUID, runtime: WorkerRuntime) -> PostingClaim | None:
    lease_seconds = runtime.settings.posting_reading_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_posting_reading(session, posting_id, lease_seconds)


async def _give_up_if_interrupted(claim: PostingClaim, runtime: WorkerRuntime) -> bool:
    return await give_up_if_interrupted(claim, database=runtime.database, settings=runtime.settings)


async def _read(claim: PostingClaim, runtime: WorkerRuntime) -> None:
    await read_claimed_posting(claim, database=runtime.database, settings=runtime.settings)


async def _record_overrun(claim: PostingClaim, runtime: WorkerRuntime) -> None:
    await record_overrun(claim, database=runtime.database, settings=runtime.settings)


async def _record_breakage(claim: PostingClaim, runtime: WorkerRuntime) -> None:
    await record_breakage(claim, database=runtime.database, settings=runtime.settings)


async def _queue_best_postings(runtime: WorkerRuntime) -> None:
    # What waits was chosen first, and counts for the day only once it is started.
    if waiting_messages(read_posting.app, POSTING_QUEUE):
        return
    posting_ids = await choose_postings_to_read(
        today=datetime.now(UTC).date(), database=runtime.database, settings=runtime.settings
    )
    for posting_id in posting_ids:
        read_posting.apply_async((str(posting_id),))


def _read_if_due(posting_id: UUID) -> None:
    claim = run_in_worker(partial(_claim, posting_id))
    if claim is None:
        return
    if run_in_worker(partial(_give_up_if_interrupted, claim)):
        logger.warning("Posting %s not read (interrupted_too_often)", posting_id)
        return
    try:
        run_slow_in_worker(partial(_read, claim))
    except POSTING_READING_PROBLEMS as error:
        level, kind = described(error)
        logger.log(level, "Posting %s not read (%s)", posting_id, kind)
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_record_overrun, claim))
        raise
    except DATABASE_UNAVAILABLE:
        raise
    except Exception:
        # Logged before it is recorded: without the database, this is all that is left of it.
        logger.exception("Posting %s not read, something broke", posting_id)
        run_in_worker(partial(_record_breakage, claim))
        raise


@shared_task(name=SWEEP_POSTINGS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_postings() -> None:
    try:
        run_in_worker(_queue_best_postings)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Best postings not looked for, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=READ_POSTING_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def read_posting(posting_id: str) -> None:
    identifier = UUID(posting_id)
    try:
        _read_if_due(identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Posting %s not read, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
