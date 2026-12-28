import asyncio
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from playwright.async_api import (
    Browser,
    BrowserContext,
    Error,
    Page,
    Playwright,
    async_playwright,
)
from playwright.async_api._context_manager import PlaywrightContextManager

from applywell.config import BrowserKind, Settings


class BrowserError(Exception):
    pass


class BrowserUnreachableError(BrowserError):
    pass


class BrowserSessionTimeoutError(BrowserError):
    pass


class BrowserGoneError(BrowserError):
    pass


class BrowserSessions:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._stopping: set[asyncio.Task[None]] = set()

    @asynccontextmanager
    async def session(self, kind: BrowserKind | None = None) -> AsyncGenerator[BrowserContext]:
        """In the browser that the settings name, unless the work needs one of a certain kind."""
        kind = kind or self._settings.browser_provider
        async with self._driver() as playwright:
            browser = await self._connect(playwright, kind)
            async with self._context(browser, kind) as context:
                yield context

    @asynccontextmanager
    async def _driver(self) -> AsyncGenerator[Playwright]:
        seconds = self._settings.browser_connect_timeout_seconds
        manager = async_playwright()
        starting = asyncio.ensure_future(manager.start())
        try:
            async with asyncio.timeout(seconds):
                # Playwright leaves its process behind when its start is cancelled.
                playwright = await asyncio.shield(starting)
        except BaseException as error:
            stopping = asyncio.create_task(self._stop_once_started(manager, starting))
            self._stopping.add(stopping)
            stopping.add_done_callback(self._stopping.discard)
            await asyncio.shield(stopping)
            if isinstance(error, TimeoutError):
                raise BrowserUnreachableError(
                    f"the browser client did not start within {seconds:g} seconds"
                ) from None
            raise
        try:
            yield playwright
        finally:
            await manager.__aexit__()

    async def _stop_once_started(
        self, manager: PlaywrightContextManager, starting: asyncio.Future[Playwright]
    ) -> None:
        await asyncio.wait([starting], timeout=self._settings.browser_connect_timeout_seconds)
        if starting.done() and not starting.cancelled() and starting.exception() is None:
            await manager.__aexit__()
        else:
            starting.cancel()

    async def _connect(self, playwright: Playwright, kind: BrowserKind) -> Browser:
        scheme, host, port = self._place_of(kind)
        seconds = self._settings.browser_connect_timeout_seconds
        try:
            async with asyncio.timeout(seconds):
                while True:
                    try:
                        # Chrome refuses a host name in the request, against DNS rebinding.
                        address = await _address_of(host, port)
                        return await playwright.chromium.connect_over_cdp(
                            f"{scheme}://{address}:{port}", timeout=seconds * 1000
                        )
                    except OSError, Error:
                        await asyncio.sleep(self._settings.browser_connect_retry_seconds)
        except TimeoutError:
            raise BrowserUnreachableError(
                f"no browser answered at {host}:{port} within {seconds:g} seconds"
            ) from None

    def _place_of(self, kind: BrowserKind) -> tuple[str, str, int]:
        if kind == "lightpanda":
            # Asked over HTTP, it would name an address that only its own container can reach.
            return "ws", self._settings.lightpanda_host, self._settings.lightpanda_port
        return "http", self._settings.browser_host, self._settings.browser_port

    @asynccontextmanager
    async def _context(self, browser: Browser, kind: BrowserKind) -> AsyncGenerator[BrowserContext]:
        seconds = self._settings.browser_session_seconds
        lost = watching = False
        try:
            async with asyncio.timeout(seconds) as deadline:

                def lose(_: Browser | Page) -> None:
                    nonlocal lost
                    if watching and not deadline.expired():
                        lost = True
                        deadline.reschedule(asyncio.get_running_loop().time())

                watching = True
                try:
                    browser.on("disconnected", lose)
                    context = await browser.new_context(accept_downloads=False)
                    context.on("page", lambda page: page.on("crash", lose))
                    yield context
                    await self._require_alive(context, kind)
                finally:
                    watching = False
        except Exception as error:
            if lost or not browser.is_connected():
                raise _gone() from None
            if isinstance(error, TimeoutError) and deadline.expired():
                raise BrowserSessionTimeoutError(
                    f"the browser session took more than {seconds:g} seconds"
                ) from None
            raise
        # The block may have swallowed the cancellation that ends it.
        if lost:
            raise _gone()

    async def _require_alive(self, context: BrowserContext, kind: BrowserKind) -> None:
        # A death that was not yet reported when the block ended shows in the answers.
        try:
            async with asyncio.timeout(self._settings.browser_connect_timeout_seconds):
                await context.cookies()
                if kind == "lightpanda":
                    # Its pages are in the process that has just answered.
                    return
                for page in context.pages:
                    await _require_answer(context, page)
        except Error, TimeoutError:
            raise _gone() from None


async def _require_answer(context: BrowserContext, page: Page) -> None:
    # The renderer answers this also while it navigates, which running a script does not.
    try:
        session = await context.new_cdp_session(page)
        await session.send("Memory.getDOMCounters")
    except Error:
        if not page.is_closed():
            raise


def _gone() -> BrowserGoneError:
    return BrowserGoneError("the browser or its page stopped during the session")


async def _address_of(host: str, port: int) -> str:
    found = await asyncio.get_running_loop().getaddrinfo(
        host, port, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    return str(found[0][4][0])
