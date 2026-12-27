import asyncio
import gc
import logging
import time

from celery import shared_task
from playwright.async_api import ConsoleMessage, Error, Page

from applywell.clients.browser import BrowserGoneError
from applywell.worker.browser_runtime import BrowserWorkerRuntime, run_browser_in_worker

PRIVATE_WORDS = "typed-into-the-form-7f3a"


async def hold_a_session(runtime: BrowserWorkerRuntime, seconds: float) -> None:
    async with runtime.browsers.session() as context:
        await context.new_page()
        await asyncio.sleep(seconds)


@shared_task(name="probe.hold")
def hold(seconds: float) -> None:
    run_browser_in_worker(lambda runtime: hold_a_session(runtime, seconds))


async def block_in_a_session(runtime: BrowserWorkerRuntime) -> None:
    async with runtime.browsers.session() as context:
        await context.new_page()
        # Holds the event loop, so that only the signal of the soft limit can end this.
        time.sleep(60)  # noqa: ASYNC251


@shared_task(name="probe.block")
def block() -> None:
    run_browser_in_worker(block_in_a_session)


async def fail_on_a_page(runtime: BrowserWorkerRuntime) -> None:
    async with runtime.browsers.session() as context:
        page = await context.new_page()
        await page.evaluate("words => { throw new Error(words) }", PRIVATE_WORDS)


@shared_task(name="probe.page_error")
def page_error() -> None:
    run_browser_in_worker(fail_on_a_page)


def raise_what_it_heard(message: ConsoleMessage) -> None:
    raise Error(message.text)


async def fail_in_a_listener(runtime: BrowserWorkerRuntime) -> None:
    # As Playwright's own logger would, were a later version to say more about a problem.
    logging.getLogger("playwright.later").error("about %s", PRIVATE_WORDS)
    async with runtime.browsers.session() as context:
        page = await context.new_page()
        page.on("console", raise_what_it_heard)
        async with page.expect_console_message():
            await page.evaluate("words => console.log(words)", PRIVATE_WORDS)


@shared_task(name="probe.listener_error")
def listener_error() -> None:
    run_browser_in_worker(fail_in_a_listener)


async def page_error_of(page: Page) -> Error:
    try:
        await page.evaluate("words => { throw new Error(words) }", PRIVATE_WORDS)
    except Error as error:
        return error
    raise RuntimeError("The page raised nothing")


async def raise_from_a_page_error(
    runtime: BrowserWorkerRuntime, raised: type[BaseException]
) -> None:
    async with runtime.browsers.session() as context:
        raise raised from await page_error_of(await context.new_page())


@shared_task(name="probe.gone_from_a_page_error")
def gone_from_a_page_error() -> None:
    run_browser_in_worker(lambda runtime: raise_from_a_page_error(runtime, BrowserGoneError))


@shared_task(name="probe.cancelled_from_a_page_error")
def cancelled_from_a_page_error() -> None:
    run_browser_in_worker(lambda runtime: raise_from_a_page_error(runtime, asyncio.CancelledError))


async def wait_in_a_session(runtime: BrowserWorkerRuntime) -> None:
    async with runtime.browsers.session() as context:
        await context.new_page()
        await asyncio.sleep(60)


# Below the deadline, so that the signal arrives while the job waits.
@shared_task(name="probe.wait", soft_time_limit=5)
def wait() -> None:
    run_browser_in_worker(wait_in_a_session)


async def forget_a_failure(runtime: BrowserWorkerRuntime) -> None:
    # What Playwright leaves behind when a call is given up and fails later.
    asyncio.get_running_loop().create_future().set_exception(Error(PRIVATE_WORDS))
    gc.collect()
    await asyncio.sleep(0)


@shared_task(name="probe.forgotten_failure")
def forgotten_failure() -> None:
    run_browser_in_worker(forget_a_failure)
