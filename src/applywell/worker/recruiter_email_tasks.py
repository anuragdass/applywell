import logging
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.contact_lookups import forget_old_contact_lookups
from applywell.db.email_sending import (
    claim_email_to_send,
    emails_to_send,
    end_interrupted_emails,
)
from applywell.db.recruiter_emails import (
    claim_email_to_prepare,
    emails_to_prepare,
    plan_recruiter_emails,
)
from applywell.schemas.applications import WantedJob
from applywell.schemas.recruiter_emails import EmailClaim
from applywell.services.alert_planning import plan_alert
from applywell.services.email_preparation import (
    EMAIL_PREPARATION_PROBLEMS,
    give_up_on_email,
    prepare_recruiter_email,
    put_back_email_after,
    record_failed_email,
)
from applywell.services.email_sending import (
    EmailTools,
    give_up_sending,
    record_failed_sending,
    send_recruiter_email,
    sending_pace,
)
from applywell.worker.model_problems import described
from applywell.worker.queues import APPLICATION_QUEUE, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker, run_slow_in_worker

SWEEP_RECRUITER_EMAILS_TASK = "applywell.sweep_recruiter_emails"
PREPARE_RECRUITER_EMAIL_TASK = "applywell.prepare_recruiter_email"
SEND_RECRUITER_EMAIL_TASK = "applywell.send_recruiter_email"

type Step = Callable[[EmailClaim, WorkerRuntime], Coroutine[object, None, None]]

logger = logging.getLogger(__name__)


def _tools(runtime: WorkerRuntime) -> EmailTools:
    return EmailTools(runtime.database, runtime.personal_mail, runtime.secrets, runtime.settings)


async def _queue_due_emails(runtime: WorkerRuntime) -> None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        await forget_old_contact_lookups(session, days=settings.contact_lookup_days)
        for account_id in await end_interrupted_emails(session, settings.application_lease_seconds):
            await plan_alert(session, account_id, settings)
        await plan_recruiter_emails(session)
    if waiting_messages(prepare.app, APPLICATION_QUEUE):
        return
    limit = settings.application_sweep_limit
    async with runtime.database.unit_of_work() as session:
        to_send = await emails_to_send(session, limit=limit, pace=sending_pace(settings))
        to_prepare = await emails_to_prepare(session, limit)
    for job in to_send:
        send.apply_async((str(job.account_id), str(job.posting_id)))
    for job in to_prepare:
        prepare.apply_async((str(job.account_id), str(job.posting_id)))


async def _claim_to_prepare(job: WantedJob, runtime: WorkerRuntime) -> EmailClaim | None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        claim = await claim_email_to_prepare(session, job, settings.application_lease_seconds)
    if claim is None or await give_up_on_email(claim, database=runtime.database, settings=settings):
        return None
    return claim


async def _claim_to_send(job: WantedJob, runtime: WorkerRuntime) -> EmailClaim | None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        claim = await claim_email_to_send(
            session,
            job,
            lease_seconds=settings.application_lease_seconds,
            pace=sending_pace(settings),
        )
    if claim is None or await give_up_sending(claim, _tools(runtime)):
        return None
    return claim


async def _prepare(claim: EmailClaim, runtime: WorkerRuntime) -> None:
    database, settings = runtime.database, runtime.settings
    try:
        await prepare_recruiter_email(
            claim,
            today=datetime.now(UTC).date(),
            database=database,
            http=runtime.http,
            settings=settings,
        )
    except EMAIL_PREPARATION_PROBLEMS as error:
        await put_back_email_after(error, claim, database=database, settings=settings)
        level, kind = described(error)
        logger.log(level, "Email about posting %s not written (%s)", claim.posting_id, kind)


async def _record_failed_preparation(claim: EmailClaim, runtime: WorkerRuntime) -> None:
    await record_failed_email(claim, database=runtime.database, settings=runtime.settings)


async def _send(claim: EmailClaim, runtime: WorkerRuntime) -> None:
    await send_recruiter_email(claim, _tools(runtime))


async def _record_failed_sending(claim: EmailClaim, runtime: WorkerRuntime) -> None:
    await record_failed_sending(claim, _tools(runtime))


def _take(claim: EmailClaim | None, step: Step, record_failure: Step) -> None:
    if claim is None:
        return
    try:
        run_slow_in_worker(partial(step, claim))
    except TimeoutError, SoftTimeLimitExceeded:
        run_in_worker(partial(record_failure, claim))
        raise
    except DATABASE_UNAVAILABLE:
        raise
    except Exception:
        # Logged before it is recorded: without the database, this is all that is left of it.
        logger.exception("Email about posting %s: something broke", claim.posting_id)
        run_in_worker(partial(record_failure, claim))
        raise


@shared_task(name=SWEEP_RECRUITER_EMAILS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_recruiter_emails() -> None:
    try:
        run_in_worker(_queue_due_emails)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Emails to recruiters not looked for, the database is unreachable (%s)",
            type(error).__name__,
        )
        raise


@shared_task(name=PREPARE_RECRUITER_EMAIL_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def prepare(account_id: str, posting_id: str) -> None:
    job = WantedJob(account_id=UUID(account_id), posting_id=UUID(posting_id))
    try:
        claim = run_in_worker(partial(_claim_to_prepare, job))
        _take(claim, _prepare, _record_failed_preparation)
    except DATABASE_UNAVAILABLE as error:
        _log_unfinished(job, error)
        raise


@shared_task(name=SEND_RECRUITER_EMAIL_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def send(account_id: str, posting_id: str) -> None:
    job = WantedJob(account_id=UUID(account_id), posting_id=UUID(posting_id))
    try:
        claim = run_in_worker(partial(_claim_to_send, job))
        _take(claim, _send, _record_failed_sending)
    except DATABASE_UNAVAILABLE as error:
        _log_unfinished(job, error)
        raise


def _log_unfinished(job: WantedJob, error: Exception) -> None:
    logger.warning(
        "Email about posting %s not finished, the database did not complete the work (%s)",
        job.posting_id,
        type(error).__name__,
    )
