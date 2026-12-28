import logging

from celery import shared_task

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.submissions import end_interrupted_sendings, submissions_to_send
from applywell.services.alert_planning import plan_alert
from applywell.worker.queues import BROWSER_QUEUE, SEND_APPLICATION_TASK, waiting_messages
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_SUBMISSIONS_TASK = "applywell.sweep_submissions"

logger = logging.getLogger(__name__)


async def _queue_approved_applications(runtime: WorkerRuntime) -> None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        for account_id in await end_interrupted_sendings(
            session, settings.submission_lease_seconds
        ):
            await plan_alert(session, account_id, settings)
    if waiting_messages(sweep_submissions.app, BROWSER_QUEUE):
        return
    async with runtime.database.unit_of_work() as session:
        submission_ids = await submissions_to_send(
            session, limit=settings.submission_sweep_limit, per_day=settings.applications_per_day
        )
    for submission_id in submission_ids:
        sweep_submissions.app.send_task(
            SEND_APPLICATION_TASK, (str(submission_id),), queue=BROWSER_QUEUE
        )


@shared_task(name=SWEEP_SUBMISSIONS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_submissions() -> None:
    try:
        run_in_worker(_queue_approved_applications)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Approved applications not looked for, the database is unreachable (%s)",
            type(error).__name__,
        )
        raise
