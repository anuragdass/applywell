import logging
from functools import partial
from uuid import UUID

from celery import shared_task

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.waiting_alerts import due_alerts
from applywell.services.question_alerts import send_question_alert
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_ALERTS_TASK = "applywell.sweep_alerts"
SEND_ALERT_TASK = "applywell.send_alert"

logger = logging.getLogger(__name__)


async def _queue_due_alerts(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        due = await due_alerts(session, runtime.settings.alert_sweep_limit)
    for subscription_id in due:
        send.apply_async(
            (str(subscription_id),), expires=runtime.settings.alert_sweep_interval_seconds
        )


async def _send(subscription_id: UUID, runtime: WorkerRuntime) -> None:
    await send_question_alert(
        subscription_id,
        alerts=runtime.alerts,
        database=runtime.database,
        settings=runtime.settings,
    )


@shared_task(name=SWEEP_ALERTS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_alerts() -> None:
    try:
        run_in_worker(_queue_due_alerts)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due alerts not looked for, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=SEND_ALERT_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def send(subscription_id: str) -> None:
    try:
        run_in_worker(partial(_send, UUID(subscription_id)))
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "An alert not sent, the database did not complete the work (%s)", type(error).__name__
        )
        raise
