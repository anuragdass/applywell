import asyncio
import logging
from collections.abc import Callable, Coroutine, Mapping

from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.browser import BrowserError, BrowserSessions
from applywell.clients.redis_client import create_redis
from applywell.config import Settings
from applywell.worker.runtime import WORKER_APPLICATION_NAME, WorkerRuntime, process_runtime
from applywell.worker.withheld import WithheldError, withheld

logger = logging.getLogger(__name__)


class BrowserWorkBrokeError(WithheldError):
    """Stands for an error of browser work, whose message could quote what was typed into a page."""


class PlaywrightLogWithheld(logging.Handler):
    # Playwright logs errors of page listeners itself, with their text and traceback.
    def emit(self, record: logging.LogRecord) -> None:
        kind = record.exc_info[0] if record.exc_info else None
        logger.log(
            record.levelno,
            "Playwright reported a problem (%s)",
            kind.__name__ if kind else "no error",
        )


def withhold_playwright_log() -> None:
    # A handler and not a filter: a filter does not see what child loggers log.
    playwright_log = logging.getLogger("playwright")
    playwright_log.handlers = [PlaywrightLogWithheld()]
    playwright_log.propagate = False


class BrowserWorkerRuntime(WorkerRuntime):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.browsers = BrowserSessions(settings)
        self.redis = create_redis(settings, WORKER_APPLICATION_NAME)
        withhold_playwright_log()
        self._loop.set_exception_handler(_report_without_message)

    def close(self) -> None:
        self.run(self.redis.aclose(), self.settings.task_deadline_seconds)
        super().close()


def _report_without_message(_: asyncio.AbstractEventLoop, context: Mapping[str, object]) -> None:
    # Playwright fails calls that nobody waits for any more, with what was typed in their message.
    logger.error(
        "An error in the background of the browser work (%s)",
        type(context.get("exception")).__name__,
    )


def run_browser_in_worker[T](
    job: Callable[[BrowserWorkerRuntime], Coroutine[object, None, T]],
) -> T:
    runtime = process_runtime()
    if not isinstance(runtime, BrowserWorkerRuntime):
        raise RuntimeError("This process has no browser")
    try:
        return runtime.run(job(runtime), runtime.settings.browser_task_deadline_seconds)
    except (BrowserError, TimeoutError, SoftTimeLimitExceeded) as error:
        # Their own messages quote nothing, but what they were raised from may.
        raise error from None
    # A cancellation that leaves the job is no Exception, and is logged with what caused it.
    except (Exception, asyncio.CancelledError) as error:
        broke = withheld(error, BrowserWorkBrokeError)
    raise broke
