import asyncio
import os
import signal
import socket
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple

import pytest
from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Page,
    Playwright,
    Route,
    async_playwright,
)
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from applywell.clients.browser import (
    BrowserGoneError,
    BrowserSessions,
    BrowserSessionTimeoutError,
    BrowserUnreachableError,
)
from applywell.config import Settings
from tests.conftest import eventually

# A listener that is missing shows as a wait that never ends, so each test has a limit.
pytestmark = [pytest.mark.usefixtures("required_environment"), pytest.mark.timeout(60)]


class Remote(NamedTuple):
    browser: Browser
    port: int

    async def contexts(self) -> int:
        session = await self.browser.new_browser_cdp_session()
        found = await session.send("Target.getBrowserContexts")
        await session.detach()
        return len(found["browserContextIds"])

    async def has_no_context(self) -> bool:
        return await self.contexts() == 0


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
        return port


async def launch(playwright: Playwright, port: int) -> Browser:
    return await playwright.chromium.launch(args=[f"--remote-debugging-port={port}"])


@pytest.fixture
async def remote() -> AsyncGenerator[Remote]:
    port = free_port()
    async with async_playwright() as playwright:
        browser = await launch(playwright, port)
        yield Remote(browser, port)
        await browser.close()


def settings_for(port: int, **changes: float) -> Settings:
    local = {"browser_host": "localhost", "browser_port": port, "browser_session_seconds": 60}
    return Settings().model_copy(update=local | changes)


@pytest.fixture
def sessions(remote: Remote) -> Callable[..., BrowserSessions]:
    def build(**changes: float) -> BrowserSessions:
        return BrowserSessions(settings_for(remote.port, **changes))

    return build


async def test_two_sessions_share_nothing_and_leave_nothing(
    remote: Remote, sessions: Callable[..., BrowserSessions]
) -> None:
    browsers = sessions()

    async with browsers.session() as first, browsers.session() as second:
        await first.add_cookies([{"name": "who", "value": "first", "url": "http://a.test"}])

        assert await second.cookies() == []
        assert await remote.contexts() == 2

    await eventually(remote.has_no_context)


@pytest.mark.parametrize("failure", [ValueError, TimeoutError, Error])
async def test_a_failure_in_the_block_is_passed_on_and_the_session_closed(
    remote: Remote, sessions: Callable[..., BrowserSessions], failure: type[Exception]
) -> None:
    async def fail() -> None:
        async with sessions().session() as context:
            await context.new_page()
            raise failure("of the caller")

    with pytest.raises(failure):
        await fail()

    await eventually(remote.has_no_context)


async def test_a_session_that_takes_too_long_is_ended(
    remote: Remote, sessions: Callable[..., BrowserSessions]
) -> None:
    async def load_for_ever() -> None:
        async with sessions(browser_session_seconds=1).session() as context:
            page = await context.new_page()
            await page.route("http://slow.test/", lambda route: asyncio.sleep(60))
            await page.goto("http://slow.test/", timeout=0)

    with pytest.raises(BrowserSessionTimeoutError, match="more than 1 seconds"):
        await load_for_ever()

    await eventually(remote.has_no_context)


async def test_a_cancelled_session_is_closed(
    remote: Remote, sessions: Callable[..., BrowserSessions]
) -> None:
    opened = asyncio.Event()

    async def hold() -> None:
        async with sessions().session() as context:
            page = await context.new_page()
            opened.set()
            await page.wait_for_selector("#never", timeout=0)

    task = asyncio.create_task(hold())
    async with asyncio.timeout(20):
        await opened.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await eventually(remote.has_no_context)


async def crash_the_browser(context: BrowserContext, page: Page) -> None:
    browser = context.browser
    assert browser is not None
    control = await browser.new_browser_cdp_session()
    with suppress(Error):
        await control.send("Browser.crash")


async def crash_the_tab(context: BrowserContext, page: Page) -> None:
    control = await context.new_cdp_session(page)
    async with page.expect_event("crash"):
        # A crashed page never answers, so the reply is not waited for.
        crashing = asyncio.create_task(control.send("Page.crash"))
    crashing.cancel()


async def crash_the_tab_unnoticed(context: BrowserContext, page: Page) -> None:
    control = await context.new_cdp_session(page)
    crashing = asyncio.create_task(control.send("Page.crash"))
    await asyncio.sleep(0)
    crashing.cancel()


async def use_after_the_browser_is_gone(context: BrowserContext, page: Page) -> None:
    await crash_the_browser(context, page)
    await page.set_content("<p>private words</p>")


async def read_the_title_after_a_crash(context: BrowserContext, page: Page) -> None:
    await crash_the_tab(context, page)
    await page.title()


async def wait_while_the_browser_goes(context: BrowserContext, page: Page) -> None:
    await crash_the_browser(context, page)
    await asyncio.sleep(60)


async def swallow_the_end(context: BrowserContext, page: Page) -> None:
    with suppress(asyncio.CancelledError):
        await wait_while_the_browser_goes(context, page)


async def fail_after_the_browser_is_gone(context: BrowserContext, page: Page) -> None:
    await crash_the_browser(context, page)
    raise ValueError("the outcome is unknown")


@pytest.mark.parametrize(
    "end",
    [
        crash_the_browser,
        crash_the_tab,
        crash_the_tab_unnoticed,
        use_after_the_browser_is_gone,
        read_the_title_after_a_crash,
        wait_while_the_browser_goes,
        swallow_the_end,
        fail_after_the_browser_is_gone,
    ],
)
async def test_a_browser_or_page_that_died_never_ends_well(
    sessions: Callable[..., BrowserSessions],
    end: Callable[[BrowserContext, Page], Awaitable[None]],
) -> None:
    async def run() -> None:
        async with sessions().session() as context:
            await end(context, await context.new_page())

    async with asyncio.timeout(30):
        with pytest.raises(BrowserGoneError):
            await run()


async def test_another_page_that_crashes_ends_the_session_at_once(
    sessions: Callable[..., BrowserSessions],
) -> None:
    async def run() -> None:
        async with sessions().session() as context:
            healthy, other = await context.new_page(), await context.new_page()
            await crash_the_tab(context, other)
            await healthy.click("#never")

    async with asyncio.timeout(10):
        with pytest.raises(BrowserGoneError):
            await run()


async def test_a_timeout_of_playwright_keeps_its_name(
    sessions: Callable[..., BrowserSessions],
) -> None:
    async def run() -> None:
        async with sessions().session() as context:
            page = await context.new_page()
            await page.click("#never", timeout=100)

    with pytest.raises(PlaywrightTimeoutError):
        await run()


async def test_a_page_that_is_still_navigating_at_the_end_is_not_taken_for_dead(
    sessions: Callable[..., BrowserSessions],
) -> None:
    async def answer_late(route: Route) -> None:
        if route.request.url.endswith("/next"):
            await asyncio.sleep(2)
        await route.fulfill(body='<a href="/next">on</a>', content_type="text/html")

    async with sessions().session() as context:
        page = await context.new_page()
        await page.route("**/*", answer_late)
        await page.goto("http://slow.test/")
        await page.get_by_text("on").click(no_wait_after=True)
        closing = await context.new_page()
        await closing.evaluate("setTimeout(() => window.close())")


def drivers() -> int:
    found = 0
    for command in Path("/proc").glob("[0-9]*/cmdline"):
        with suppress(FileNotFoundError, ProcessLookupError):
            found += b"run-driver" in command.read_bytes()
    return found


async def test_a_session_cancelled_at_any_moment_of_its_start_leaves_no_driver(
    sessions: Callable[..., BrowserSessions],
) -> None:
    browsers = sessions()
    before = drivers()

    async def open_and_hold() -> None:
        async with browsers.session():
            await asyncio.sleep(60)

    for delay in range(0, 600, 15):
        task = asyncio.create_task(open_and_hold())
        await asyncio.sleep(delay / 1000)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    async def none_left() -> bool:
        return drivers() == before

    await eventually(none_left)


def exists(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


async def test_a_driver_that_hangs_is_given_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    number = tmp_path / "number"
    hanging = tmp_path / "node"
    hanging.write_text(f"#!/bin/sh\necho $$ > {number}\nexec sleep 30\n")
    hanging.chmod(0o755)
    monkeypatch.setenv("PLAYWRIGHT_NODEJS_PATH", str(hanging))
    settings = settings_for(free_port(), browser_connect_timeout_seconds=1)

    async with asyncio.timeout(10):
        with pytest.raises(BrowserUnreachableError, match="did not start within 1 seconds"):
            async with BrowserSessions(settings).session():
                pytest.fail("the client never started")

    # Playwright gives no way to end a driver that never started, so the test ends its own.
    pid = int(number.read_text())
    os.kill(pid, signal.SIGKILL)

    async def reaped() -> bool:
        return not exists(pid)

    await eventually(reaped)


async def test_a_session_waits_for_a_free_place(
    remote: Remote, sessions: Callable[..., BrowserSessions]
) -> None:
    browsers = sessions(browser_sessions_at_once=1)
    second_opened = asyncio.Event()

    async def open_second() -> None:
        async with browsers.session():
            second_opened.set()

    async with browsers.session():
        task = asyncio.create_task(open_second())
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(1):
                await second_opened.wait()
        assert await remote.contexts() == 1
    async with asyncio.timeout(20):
        await task


async def test_downloads_are_refused(sessions: Callable[..., BrowserSessions]) -> None:
    async with sessions().session() as context:
        page = await context.new_page()
        await page.set_content('<a download="a.txt" href="data:text/plain,a">get</a>')
        async with page.expect_download() as download:
            await page.get_by_text("get").click()

        with pytest.raises(Error, match="accept_downloads"):
            await (await download.value).path()


async def test_a_browser_that_is_still_starting_is_waited_for() -> None:
    port = free_port()
    async with async_playwright() as playwright:

        async def start_late() -> Browser:
            await asyncio.sleep(1)
            return await launch(playwright, port)

        starting = asyncio.create_task(start_late())
        async with BrowserSessions(settings_for(port)).session() as context:
            assert await context.new_page()
        await (await starting).close()


async def test_a_browser_that_is_not_there_is_named() -> None:
    port = free_port()
    settings = settings_for(port, browser_connect_timeout_seconds=1)

    with pytest.raises(BrowserUnreachableError, match=rf"localhost:{port} within 1 seconds"):
        async with BrowserSessions(settings).session():
            pytest.fail("there is no browser to open a session in")
