import logging
from functools import partial

from celery import shared_task

from applywell.db.account_sessions import delete_expired_sessions
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.events import prune_events as delete_old_events
from applywell.db.events import send_heartbeat
from applywell.worker.runtime import WorkerRuntime, run_in_worker

HEARTBEAT_TASK = "applywell.heartbeat"
PRUNE_EVENTS_TASK = "applywell.prune_events"
PRUNE_SESSIONS_TASK = "applywell.prune_sessions"

logger = logging.getLogger(__name__)
cleanup_task = partial(
    shared_task,
    autoretry_for=DATABASE_UNAVAILABLE,
    retry_backoff=True,
    retry_jitter=True,
)


async def _send_heartbeat(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await send_heartbeat(session)


async def _prune_events(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await delete_old_events(session, runtime.settings.events_retention_count)


async def _prune_sessions(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await delete_expired_sessions(session)


@shared_task(name=HEARTBEAT_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def heartbeat() -> None:
    try:
        run_in_worker(_send_heartbeat)
    except DATABASE_UNAVAILABLE as error:
        # Celery reports expected errors at INFO, which a quieter LOG_LEVEL would hide.
        logger.warning("Heartbeat not sent, the database is unreachable (%s)", type(error).__name__)
        raise


@cleanup_task(name=PRUNE_EVENTS_TASK)
def prune_events() -> None:
    run_in_worker(_prune_events)


@cleanup_task(name=PRUNE_SESSIONS_TASK)
def prune_sessions() -> None:
    run_in_worker(_prune_sessions)
