"""Shows a page of the browser as it changes, and lets a person act on it as if it were theirs."""

import base64
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Final

from playwright.async_api import Error, FileChooser, Page, Request, Route, ScreencastFrame

from applywell.clients.newest import Newest
from applywell.schemas.live_view import (
    HandMove,
    KeyPress,
    Look,
    PageFrame,
    PointerMove,
    Typing,
    WheelTurn,
)

_WIDTHS: Final = (320, 1280)
_HEIGHTS: Final = (320, 1000)


class LivePage:
    def __init__(
        self,
        page: Page,
        *,
        picture_quality: int,
        sends_an_application: Callable[[Request], bool],
    ) -> None:
        self._page = page
        self._sends_an_application = sends_an_application
        self._quality = picture_quality
        self._last: PageFrame | None = None
        self.frames: Newest[PageFrame] = Newest()

    @asynccontextmanager
    async def shown(self) -> AsyncGenerator[None]:
        """The person can send the application and go nowhere else with it, and nothing opens that
        they could not see."""
        context = self._page.context
        longest = max(_WIDTHS[1], _HEIGHTS[1])
        await context.route("**/*", self._stay)
        context.on("page", _close)
        self._page.on("filechooser", _leave_closed)
        try:
            async with await self._page.screencast.start(
                on_frame=self._keep,
                quality=self._quality,
                size={"width": longest, "height": longest},
            ):
                yield
        finally:
            self._page.remove_listener("filechooser", _leave_closed)
            context.remove_listener("page", _close)
            await context.unroute("**/*", self._stay)

    async def do(self, move: HandMove) -> None:
        match move:
            case Look(width=width, height=height):
                await self._page.set_viewport_size(
                    {"width": _within(width, _WIDTHS), "height": _within(height, _HEIGHTS)}
                )
                # A page that has not changed sends no frame, and this person has not seen it yet.
                if self._last:
                    self.frames.put(self._last)
            case PointerMove(action=action, x=x, y=y):
                await self._point_at(x, y)
                if action == "down":
                    await self._page.mouse.down()
                elif action == "up":
                    await self._page.mouse.up()
            case WheelTurn(x=x, y=y, across=across, down=down):
                await self._point_at(x, y)
                await self._page.mouse.wheel(across, down)
            case KeyPress(key=key):
                await self._page.keyboard.press(key)
            case Typing(text=text):
                # Letter by letter, since a field for a code moves on with each of them.
                await self._page.keyboard.type(text)

    async def _point_at(self, x: float, y: float) -> None:
        size = self._page.viewport_size
        if size is None:
            raise RuntimeError("the page has no size of its own")
        await self._page.mouse.move(x * size["width"], y * size["height"])

    def _keep(self, frame: ScreencastFrame) -> None:
        self._last = PageFrame(
            width=frame["viewportWidth"],
            height=frame["viewportHeight"],
            picture=base64.b64encode(frame["data"]).decode("ascii"),
        )
        self.frames.put(self._last)

    async def _stay(self, route: Route) -> None:
        request = route.request
        if not request.is_navigation_request():
            await route.fallback()
            return
        try:
            leaves = request.frame == self._page.main_frame
        except Error:
            # Only a new window asks before it has a frame. It can be closed once it has loaded.
            await route.fulfill(body="")
            return
        if leaves and not self._sends_an_application(request):
            # Any other error would put a page about the error in the place of the form.
            await route.abort("aborted")
        else:
            await route.fallback()


async def _close(page: Page) -> None:
    await page.close()


def _leave_closed(_: FileChooser) -> None:
    """Listening alone keeps the browser from opening a window for files."""


def _within(wanted: int, limits: tuple[int, int]) -> int:
    least, most = limits
    return min(max(wanted, least), most)
