import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.interviews import claim_interview, interviews_to_prepare
from applywell.schemas.applications import WantedJob
from applywell.schemas.interviews import InterviewClaim
from applywell.services.interview_preparation import (
    give_up_on_interview,
    prepare_interview,
    put_back_interview_after,
    record_failed_interview,
)
from applywell.services.preparation_waits import PREPARATION_PROBLEMS
from applywell.worker.model_problems import described
from applywell.worker.queues import APPLICATION_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker

SWEEP_INTERVIEWS_TASK = "applywell.sweep_interviews"
PREPARE_INTERVIEW_TASK = "applywell.prepare_interview"

logger = logging.getLogger(__name__)


async def _queue_due_interviews(runtime: WorkerRuntime) -> None:
    if waiting_messages(prepare.app, APPLICATION_QUEUE):
        return
    async with runtime.database.unit_of_work() as session:
        jobs = await interviews_to_prepare(session, runtime.settings.application_sweep_limit)
    for job in jobs:
        prepare.apply_async((str(job.account_id), str(job.posting_id)))


async def _claim(job: WantedJob, runtime: WorkerRuntime) -> InterviewClaim | None:
    lease_seconds = runtime.settings.application_lease_seconds
    async with runtime.database.unit_of_work() as session:
        claim = await claim_interview(session, job, lease_seconds)
    if claim is None or await give_up_on_interview(
        claim, database=runtime.database, settings=runtime.settings
    ):
        return None
    return claim


async def _prepare(claim: InterviewClaim, runtime: WorkerRuntime) -> None:
    database, settings = runtime.database, runtime.settings
    today = datetime.now(UTC).date()
    try:
        await prepare_interview(claim, today=today, database=database, settings=settings)
    except PREPARATION_PROBLEMS as error:
        await put_back_interview_after(error, claim, database=database, settings=settings)
        raise


async def _record_failure(claim: InterviewClaim, runtime: WorkerRuntime) -> None:
    await record_failed_interview(claim, database=runtime.database, settings=runtime.settings)


def _prepare_if_due(job: WantedJob) -> None:
    claim = run_in_worker(partial(_claim, job))
    if claim is None:
        return
    try:
        run_slow_in_worker(partial(_prepare, claim))
    except PREPARATION_PROBLEMS as error:
        level, kind = described(error)
        logger.log(level, "Interview for posting %s not prepared (%s)", job.posting_id, kind)
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_record_failure, claim))
        raise
    except DATABASE_UNAVAILABLE:
        raise
    except Exception:
        # Logged before it is recorded: without the database, this is all that is left of it.
        logger.exception("Interview for posting %s not prepared, something broke", job.posting_id)
        run_in_worker(partial(_record_failure, claim))
        raise


@shared_task(name=SWEEP_INTERVIEWS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_interviews() -> None:
    try:
        run_in_worker(_queue_due_interviews)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Interviews not looked for, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=PREPARE_INTERVIEW_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def prepare(account_id: str, posting_id: str) -> None:
    job = WantedJob(account_id=UUID(account_id), posting_id=UUID(posting_id))
    try:
        _prepare_if_due(job)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Interview for posting %s not prepared, the database did not complete the work (%s)",
            job.posting_id,
            type(error).__name__,
        )
        raise
