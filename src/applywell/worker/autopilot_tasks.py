import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task

from applywell.db.accounts import AccountNotFoundError
from applywell.db.autopilot import accounts_on_autopilot
from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.services.autopilot_choice import choose_jobs
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_AUTOPILOTS_TASK = "applywell.sweep_autopilots"
CHOOSE_JOBS_TASK = "applywell.choose_jobs"

logger = logging.getLogger(__name__)


class ChoiceBrokeError(Exception):
    """Stands for an unexpected error, whose message could quote the profile."""


async def _queue_choices(runtime: WorkerRuntime) -> None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        account_ids = await accounts_on_autopilot(session, settings.autopilot_sweep_limit)
    for account_id in account_ids:
        choose_jobs_for_account.apply_async(
            (str(account_id),), expires=settings.autopilot_sweep_interval_seconds
        )


async def _choose(account_id: UUID, runtime: WorkerRuntime) -> None:
    chosen = await choose_jobs(
        account_id,
        today=datetime.now(UTC).date(),
        database=runtime.database,
        settings=runtime.settings,
    )
    if chosen:
        logger.info("Autopilot chose %d jobs for account %s", chosen, account_id)


@shared_task(name=SWEEP_AUTOPILOTS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_autopilots() -> None:
    try:
        run_in_worker(_queue_choices)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Jobs not chosen by autopilot, the database is unreachable (%s)", type(error).__name__
        )
        raise


@shared_task(name=CHOOSE_JOBS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def choose_jobs_for_account(account_id: str) -> None:
    identifier = UUID(account_id)
    try:
        run_in_worker(partial(_choose, identifier))
    except AccountNotFoundError:
        logger.info("Autopilot chose no jobs, account %s no longer exists", identifier)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Autopilot chose no jobs for account %s, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
    except Exception as error:
        broke = ChoiceBrokeError(type(error).__name__)
        raise broke.with_traceback(error.__traceback__) from None
