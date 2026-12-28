import asyncio
import base64
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import BrowserContext, Locator, Page, expect
from pydantic import ValidationError

from applywell.clients.live_page import LivePage
from applywell.schemas.live_view import (
    HandMoves,
    KeyPress,
    Look,
    PageFrame,
    PointerMove,
    Typing,
    WheelTurn,
)

ADDRESS = "https://form.practice.test/"
ELSEWHERE = "https://elsewhere.practice.test/"
PAGE = f"""<!doctype html>
<body style="margin: 0; height: 4000px">
  <input id="name" style="display: block; width: 100%; height: 40px">
  <input id="next" style="display: block; width: 100%; height: 40px">
  <a href="{ELSEWHERE}" style="display: block; height: 40px">Leave</a>
  <a href="{ELSEWHERE}" target="_blank" style="display: block; height: 40px">Open</a>
  <input type="file" style="display: block; width: 100%; height: 40px">
  <iframe src="{ELSEWHERE}frame"></iframe>
</body>"""


@pytest.fixture
async def page(context: BrowserContext) -> AsyncGenerator[Page]:
    await context.route(
        "**/*",
        lambda route: route.fulfill(content_type="text/html", body=PAGE_OF[route.request.url]),
    )
    opened = await context.new_page()
    await opened.goto(ADDRESS)
    yield opened
    await opened.close()
    await context.unroute_all()


PAGE_OF = {
    ADDRESS: PAGE,
    ELSEWHERE: "<p>Elsewhere</p>",
    f"{ELSEWHERE}frame": f'<a href="{ELSEWHERE}check">Check</a>',
    f"{ELSEWHERE}check": "<p>Checked</p>",
}


@asynccontextmanager
async def shown(page: Page) -> AsyncGenerator[LivePage]:
    live = LivePage(page, picture_quality=60, sends_an_application=lambda _: False)
    async with live.shown():
        yield live


async def next_frame(live: LivePage) -> PageFrame:
    async with asyncio.timeout(5):
        return await live.frames.take()


async def press(live: LivePage, page: Page, place: Locator) -> None:
    box, size = await place.bounding_box(), page.viewport_size
    assert box
    assert size
    x = (box["x"] + box["width"] / 2) / size["width"]
    y = (box["y"] + box["height"] / 2) / size["height"]
    for action in ("down", "up"):
        await live.do(PointerMove.model_validate({"action": action, "x": x, "y": y}))


async def test_the_page_is_shown_as_it_is_and_again_when_it_changes(page: Page) -> None:
    async with shown(page) as live:
        first = await next_frame(live)
        await page.evaluate("document.body.style.background = 'teal'")
        async with asyncio.timeout(5):
            while (await live.frames.take()).picture == first.picture:
                pass

    assert base64.b64decode(first.picture).startswith(b"\xff\xd8")
    assert (first.width, first.height) == (1280, 720)


@pytest.mark.parametrize(
    ("room", "expected"),
    [((390, 600), (390, 600)), ((20, 20), (320, 320)), ((3000, 3000), (1280, 1000))],
)
async def test_the_page_takes_the_width_of_the_one_who_looks(
    page: Page, room: tuple[int, int], expected: tuple[int, int]
) -> None:
    async with shown(page) as live:
        await live.do(Look(width=room[0], height=room[1]))
        async with asyncio.timeout(5):
            while True:
                frame = await live.frames.take()
                if (frame.width, frame.height) == expected:
                    break


async def test_whoever_begins_to_look_gets_a_page_that_has_not_changed(page: Page) -> None:
    async with shown(page) as live:
        await live.do(Look(width=1280, height=720))
        await next_frame(live)
        await asyncio.sleep(0.5)
        while True:
            try:
                async with asyncio.timeout(0.3):
                    await live.frames.take()
            except TimeoutError:
                break

        await live.do(Look(width=1280, height=720))

        assert (await next_frame(live)).width == 1280


async def test_the_person_presses_types_and_scrolls(page: Page) -> None:
    async with shown(page) as live:
        await press(live, page, page.locator("#name"))
        await live.do(Typing(text="Zoë 7"))
        await live.do(KeyPress(key="Backspace"))
        await live.do(KeyPress(key="Tab"))
        await live.do(Typing(text="next"))
        await live.do(KeyPress(key="Shift+Tab"))
        await live.do(Typing(text="!"))
        await expect(page.locator("#name")).to_have_value("!")
        await expect(page.locator("#next")).to_have_value("next")

        await live.do(WheelTurn(x=0.5, y=0.5, across=0, down=300))
        await page.wait_for_function("window.scrollY === 300")


async def test_the_page_cannot_be_left_and_nothing_opens_beside_it(page: Page) -> None:
    async with shown(page) as live:
        await press(live, page, page.locator("#name"))
        await live.do(Typing(text="kept"))
        await press(live, page, page.get_by_text("Leave"))
        async with page.context.expect_page() as opening:
            await press(live, page, page.get_by_text("Open"))
        opened = await opening.value
        if not opened.is_closed():
            await opened.wait_for_event("close")
        async with page.expect_event("filechooser"):
            await press(live, page, page.locator("[type=file]"))

        assert page.url == ADDRESS
        await expect(page.locator("#name")).to_have_value("kept")
        assert page.context.pages == [page]


async def test_a_check_in_a_frame_of_the_page_can_move_on(page: Page) -> None:
    async with shown(page) as live:
        frame = page.frame_locator("iframe")
        await press(live, page, frame.get_by_text("Check"))
        await expect(frame.get_by_text("Checked")).to_be_visible()


@pytest.mark.parametrize("text", ["", "a\nb", "\x1b", "\t", "x" * 1001])
def test_text_cannot_press_a_key(text: str) -> None:
    with pytest.raises(ValidationError) as refused:
        Typing(text=text)
    assert not text or text not in str(refused.value)


def test_only_so_much_is_taken_at_once() -> None:
    with pytest.raises(ValidationError):
        HandMoves(moves=(KeyPress(key="Tab"),) * 51)
    with pytest.raises(ValidationError):
        KeyPress.model_validate({"key": "Control+W"})
    with pytest.raises(ValidationError):
        PointerMove(action="move", x=1.01, y=0)
