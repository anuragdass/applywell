import logging

from celery import shared_task

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.events import prune_events as delete_old_events
from applywell.db.events import send_heartbeat
from applywell.worker.runtime import WorkerRuntime, run_in_worker

HEARTBEAT_TASK = "applywell.heartbeat"
PRUNE_EVENTS_TASK = "applywell.prune_events"

logger = logging.getLogger(__name__)


async def _send_heartbeat(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await send_heartbeat(session)


async def _prune_events(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await delete_old_events(session, runtime.settings.events_retention_count)


@shared_task(name=HEARTBEAT_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def heartbeat() -> None:
    try:
        run_in_worker(_send_heartbeat)
    except DATABASE_UNAVAILABLE as error:
        # Celery reports expected errors at INFO, which a quieter LOG_LEVEL would hide.
        logger.warning("Heartbeat not sent, the database is unreachable (%s)", type(error).__name__)
        raise


@shared_task(
    name=PRUNE_EVENTS_TASK,
    autoretry_for=DATABASE_UNAVAILABLE,
    retry_backoff=True,
    retry_jitter=True,
)
def prune_events() -> None:
    run_in_worker(_prune_events)
