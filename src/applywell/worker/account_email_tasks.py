import logging
from functools import partial
from uuid import UUID

from celery import shared_task

from applywell.db.account_emails import due_account_emails
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.services.account_emails import send_account_email
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_ACCOUNT_EMAILS_TASK = "applywell.sweep_account_emails"
SEND_ACCOUNT_EMAIL_TASK = "applywell.send_account_email"

logger = logging.getLogger(__name__)


async def _queue_due_emails(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        due = await due_account_emails(session, runtime.settings.account_email_sweep_limit)
    for email_id in due:
        send.apply_async(
            (str(email_id),), expires=runtime.settings.account_email_sweep_interval_seconds
        )


async def _send(email_id: UUID, runtime: WorkerRuntime) -> None:
    await send_account_email(
        email_id, mail=runtime.mail, database=runtime.database, settings=runtime.settings
    )


@shared_task(name=SWEEP_ACCOUNT_EMAILS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_account_emails() -> None:
    try:
        run_in_worker(_queue_due_emails)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due emails not looked for, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=SEND_ACCOUNT_EMAIL_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def send(email_id: str) -> None:
    try:
        run_in_worker(partial(_send, UUID(email_id)))
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "An account email not finished, the database did not complete the work (%s)",
            type(error).__name__,
        )
        raise
