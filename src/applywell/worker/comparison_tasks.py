import logging
from datetime import UTC, datetime
from functools import partial
from uuid import UUID

from celery import shared_task

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.db.posting_verdicts import accounts_to_compare
from applywell.services.posting_comparison import compare_read_postings
from applywell.worker.runtime import WorkerRuntime, run_in_worker

SWEEP_COMPARISONS_TASK = "applywell.sweep_comparisons"
COMPARE_POSTINGS_TASK = "applywell.compare_postings"

logger = logging.getLogger(__name__)


class ComparisonBrokeError(Exception):
    """Stands for an unexpected error, whose message could quote the profile."""


async def _queue_due_comparisons(runtime: WorkerRuntime) -> None:
    settings = runtime.settings
    async with runtime.database.unit_of_work() as session:
        account_ids = await accounts_to_compare(
            session, datetime.now(UTC).date(), settings.posting_comparison_sweep_limit
        )
    for account_id in account_ids:
        compare_postings.apply_async(
            (str(account_id),), expires=settings.posting_comparison_sweep_interval_seconds
        )


async def _compare(account_id: UUID, runtime: WorkerRuntime) -> None:
    await compare_read_postings(
        account_id,
        today=datetime.now(UTC).date(),
        database=runtime.database,
        settings=runtime.settings,
    )


@shared_task(name=SWEEP_COMPARISONS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def sweep_comparisons() -> None:
    try:
        run_in_worker(_queue_due_comparisons)
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Due comparisons not looked for, the database is unreachable (%s)",
            type(error).__name__,
        )
        raise


@shared_task(name=COMPARE_POSTINGS_TASK, max_retries=0, throws=DATABASE_UNAVAILABLE)
def compare_postings(account_id: str) -> None:
    identifier = UUID(account_id)
    try:
        run_in_worker(partial(_compare, identifier))
    except DATABASE_UNAVAILABLE as error:
        logger.warning(
            "Postings not compared for account %s, the database did not complete the work (%s)",
            identifier,
            type(error).__name__,
        )
        raise
    except Exception as error:
        broke = ComparisonBrokeError(type(error).__name__)
        raise broke.with_traceback(error.__traceback__) from None
