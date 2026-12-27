import logging

from celery import shared_task
from celery.exceptions import SoftTimeLimitExceeded

from applywell.clients.browser import BrowserError
from applywell.worker.browser_runtime import (
    BrowserWorkBrokeError,
    BrowserWorkerRuntime,
    run_browser_in_worker,
)
from applywell.worker.queues import CHECK_BROWSER_TASK

logger = logging.getLogger(__name__)


async def _open_a_page(runtime: BrowserWorkerRuntime) -> None:
    async with runtime.browsers.session() as context:
        page = await context.new_page()
        await page.set_content("<title>ready</title>")


@shared_task(name=CHECK_BROWSER_TASK, max_retries=0)
def check_browser() -> None:
    try:
        run_browser_in_worker(_open_a_page)
    except (BrowserError, BrowserWorkBrokeError, TimeoutError, SoftTimeLimitExceeded) as error:
        # Reported and not raised: nothing waits for this task, and one plain line says it all.
        logger.error(
            "The browser cannot be used: %s. Check that the browser service is running, "
            "and BROWSER_HOST and BROWSER_PORT.",
            str(error) or type(error).__name__,
        )
    else:
        logger.info("The browser answers: a page was opened in it")
