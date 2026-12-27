import logging
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.job_feed import JobFeedError
from applywell.db.application_forms import claim_form_reading, postings_with_a_form_to_read
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.schemas.application_forms import FormClaim
from applywell.services.form_reading import put_off, put_off_if_interrupted, read_claimed_form
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_FORMS_TASK = "applywell.sweep_forms"
READ_FORM_TASK = "applywell.read_form"

logger = logging.getLogger(__name__)


async def _queue_due_forms(runtime: WorkerRuntime) -> None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        posting_ids = await postings_with_a_form_to_read(
            session, settings.application_form_sweep_limit
        )
    for posting_id in posting_ids:
        read_form.apply_async(
            (str(posting_id),), expires=settings.application_form_sweep_interval_seconds
        )


async def _claim(posting_id: UUID, runtime: WorkerRuntime) -> FormClaim | None:
    lease_seconds = runtime.settings.application_form_lease_seconds
    async with runtime.database.unit_of_work() as session:
        return await claim_form_reading(session, posting_id, lease_seconds)


async def _put_off_if_interrupted(claim: FormClaim, runtime: WorkerRuntime) -> bool:
    return await put_off_if_interrupted(claim, database=runtime.database, settings=runtime.settings)


async def _read(claim: FormClaim, runtime: WorkerRuntime) -> None:
    await read_claimed_form(
        claim, database=runtime.database, http=runtime.http, settings=runtime.settings
    )


async def _record_overrun(claim: FormClaim, runtime: WorkerRuntime) -> None:
    await put_off(claim, "read_timed_out", database=runtime.database, settings=runtime.settings)


def _read_if_due(posting_id: UUID) -> None:
    claim = run_in_worker(partial(_claim, posting_id))
    if claim is None:
        return
    if run_in_worker(partial(_put_off_if_interrupted, claim)):
        logger.warning("Form of posting %s not read (read_interrupted)", posting_id)
        return
    try:
        run_in_worker(partial(_read, claim))
    except JobFeedError as error:
        logger.warning("Form of posting %s not read (%s)", posting_id, error.code)
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(_record_overrun, claim))
        raise


@shared_task(name=SWEEP_FORMS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_forms() -> None:
    try:
        run_in_worker(_queue_due_forms)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Application forms not looked for, the database is unreachable (%s)",
            type(error).__name__,
        )
        raise


@shared_task(name=READ_FORM_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def read_form(posting_id: str) -> None:
    identifier = UUID(posting_id)
    try:
        _read_if_due(identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Form of posting %s not read, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
