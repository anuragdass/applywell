import logging
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.browser import BrowserError, BrowserUnreachableError
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.submissions import claim_submission
from applywell.schemas.submissions import SubmissionClaim
from applywell.services.application_sending import (
    SendingTools,
    put_back,
    record_failed_attempt,
    send_application,
    stop_after_too_many_attempts,
)
from applywell.services.attended_sending import attend_application
from applywell.worker.browser_runtime import (
    BrowserWorkBrokeError,
    BrowserWorkerRuntime,
    run_browser_in_worker,
)
from applywell.worker.queues import SEND_APPLICATION_TASK
from applywell.worker.runtime import WorkerRuntime, run_in_worker

_PROBLEMS = (BrowserError, BrowserWorkBrokeError, TimeoutError, SoftTimeLimitExceeded)

logger = logging.getLogger(__name__)


async def _claim(submission_id: UUID, runtime: WorkerRuntime) -> SubmissionClaim | None:
    settings, database = runtime.settings, runtime.database
    async with database.unit_of_work() as session:
        claim = await claim_submission(
            session,
            submission_id,
            lease_seconds=settings.submission_lease_seconds,
            per_day=settings.applications_per_day,
        )
    if claim and await stop_after_too_many_attempts(claim, database=database, settings=settings):
        logger.error("Application %s given up, its attempts never ended", submission_id)
        return None
    return claim


async def _send(claim: SubmissionClaim, runtime: BrowserWorkerRuntime) -> None:
    tools = SendingTools(
        database=runtime.database,
        browsers=runtime.browsers,
        http=runtime.http,
        redis=runtime.redis,
        settings=runtime.settings,
    )
    if claim.attended:
        await attend_application(claim, tools)
    else:
        await send_application(claim, tools)


async def _put_back(claim: SubmissionClaim, runtime: WorkerRuntime) -> None:
    await put_back(claim, database=runtime.database, settings=runtime.settings)


async def _record_failure(claim: SubmissionClaim, runtime: WorkerRuntime) -> None:
    await record_failed_attempt(claim, database=runtime.database, settings=runtime.settings)


def _send_if_due(submission_id: UUID) -> None:
    claim = run_in_worker(partial(_claim, submission_id))
    if claim is None:
        return
    try:
        run_browser_in_worker(partial(_send, claim))
    except BrowserUnreachableError:
        # A browser of ours that does not run says nothing about the application.
        logger.error("Application %s waits, the browser cannot be used", submission_id)
        run_in_worker(partial(_put_back, claim))
    except _PROBLEMS as error:
        # Its kind alone: the message could quote what was typed into the page.
        kind = str(error) if isinstance(error, BrowserWorkBrokeError) else type(error).__name__
        logger.error("The sending of application %s broke off (%s)", submission_id, kind)
        run_in_worker(partial(_record_failure, claim))


@shared_task(name=SEND_APPLICATION_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def send(submission_id: str) -> None:
    try:
        _send_if_due(UUID(submission_id))
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Application %s not sent, the database did not complete the work (%s)",
            submission_id,
            type(error).__name__,
        )
        raise
