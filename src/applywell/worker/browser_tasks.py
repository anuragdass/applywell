import logging
from collections.abc import Mapping
from typing import Final

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.browser import BrowserError
from applywell.config import BrowserKind
from applywell.worker.browser_runtime import (
    BrowserWorkBrokeError,
    BrowserWorkerRuntime,
    run_browser_in_worker,
)
from applywell.worker.queues import CHECK_BROWSER_TASK
from applywell.worker.runtime import process_runtime

logger = logging.getLogger(__name__)


_WHAT_TO_CHECK: Final[Mapping[BrowserKind, str]] = {
    "chromium": "the browser service is running, and BROWSER_HOST and BROWSER_PORT",
    "lightpanda": (
        "COMPOSE_PROFILES names lightpanda, that its service is running, "
        "and LIGHTPANDA_HOST and LIGHTPANDA_PORT"
    ),
}


@shared_task(name=CHECK_BROWSER_TASK, max_retries=0)
def check_browser() -> None:
    for kind in process_runtime().settings.browsers_in_use:
        _check(kind)


def _check(kind: BrowserKind) -> None:
    async def open_a_page(runtime: BrowserWorkerRuntime) -> None:
        async with runtime.browsers.session(kind) as context:
            page = await context.new_page()
            await page.set_content("<title>ready</title>")

    try:
        run_browser_in_worker(open_a_page)
    except (BrowserError, BrowserWorkBrokeError, TimeoutError, SoftTimeLimitExceeded) as error:
        # Reported and not raised: nothing waits for this task, and one plain line says it all.
        logger.error(
            "The browser cannot be used (%s): %s. Check that %s.",
            kind,
            str(error) or type(error).__name__,
            _WHAT_TO_CHECK[kind],
        )
    else:
        logger.info("The browser answers (%s): a page was opened in it", kind)
