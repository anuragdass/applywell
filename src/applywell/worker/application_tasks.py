import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.db.applications import applications_to_prepare, claim_application
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.graphs.application import PreparationContext, prepare_application
from applywell.schemas.applications import ApplicationClaim, WantedJob
from applywell.services.preparation_waits import (
    PREPARATION_PROBLEMS,
    may_ask_the_model,
    put_back_after,
    put_back_broken,
)
from applywell.worker.model_problems import described
from applywell.worker.queues import APPLICATION_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker

SWEEP_APPLICATIONS_TASK = "applywell.sweep_applications"
PREPARE_APPLICATION_TASK = "applywell.prepare_application"

logger = logging.getLogger(__name__)


async def _queue_due_applications(runtime: WorkerRuntime) -> None:
    if waiting_messages(prepare.app, APPLICATION_QUEUE):
        return
    async with runtime.database.unit_of_work() as session:
        jobs = await applications_to_prepare(session, runtime.settings.application_sweep_limit)
    for job in jobs:
        prepare.apply_async((str(job.account_id), str(job.posting_id)))


async def _claim(job: WantedJob, runtime: WorkerRuntime) -> ApplicationClaim | None:
    lease_seconds = runtime.settings.application_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_application(session, job, lease_seconds)


async def _prepare(claim: ApplicationClaim, runtime: WorkerRuntime) -> None:
    database, settings = runtime.database, runtime.settings
    context = PreparationContext(
        database=database,
        settings=settings,
        today=datetime.now(UTC).date(),
        may_ask_the_model=may_ask_the_model(claim, settings),
    )
    try:
        await prepare_application(claim, context)
    except PREPARATION_PROBLEMS as error:
        await put_back_after(error, claim, database=database, settings=settings)
        raise


async def _put_back_broken(claim: ApplicationClaim, runtime: WorkerRuntime) -> None:
    await put_back_broken(claim, database=runtime.database, settings=runtime.settings)


def _prepare_if_due(job: WantedJob) -> None:
    claim = run_in_worker(partial(_claim, job))
    if claim is None:
        return
    try:
        run_slow_in_worker(partial(_prepare, claim))
    except PREPARATION_PROBLEMS as error:
        level, kind = described(error)
        logger.log(level, "Application %s not prepared (%s)", claim.application_id, kind)
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_put_back_broken, claim))
        raise
    except DATABASE_UNAVAILABLE:
        raise
    except Exception:
        # Logged before it is recorded: without the database, this is all that is left of it.
        logger.exception("Application %s not prepared, something broke", claim.application_id)
        run_in_worker(partial(_put_back_broken, claim))
        raise


@shared_task(name=SWEEP_APPLICATIONS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_applications() -> None:
    try:
        run_in_worker(_queue_due_applications)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due applications not looked for, the database is unreachable (%s)",
            type(error).__name__,
        )
        raise


@shared_task(name=PREPARE_APPLICATION_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def prepare(account_id: str, posting_id: str) -> None:
    job = WantedJob(account_id=UUID(account_id), posting_id=UUID(posting_id))
    try:
        _prepare_if_due(job)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Application for posting %s not prepared, the database did not complete the work (%s)",
            job.posting_id,
            type(error).__name__,
        )
        raise
