import asyncio
import os
import re
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from typing import Literal, Self

import pytest
from playwright.async_api import (
    BrowserContext,
    CDPSession,
    FilePayload,
    Locator,
    Page,
    Route,
    async_playwright,
    expect,
)

from applywell.schemas.resumes import MEBIBYTE
from applywell.web.design_tokens import READABLE_TEXT, VISIBLE_EDGE
from tests.conftest import eventually
from tests.tcp_link import TcpLink
from tests.web.conftest import RunningApp, after_the_quiet_moment
from tests.web.test_browser import MEASURE_CONTRAST
from tests.web.test_fields_browser import SIDEWAYS, STICKING_OUT, TWICE_AS_LARGE
from tests.web.upload_site import ANSWER_LIMIT_MS, UploadSite, running_upload_site

PDF = "application/pdf"
SMALL: FilePayload = {"name": "Asha resume.pdf", "mimeType": PDF, "buffer": b"%PDF" * 61440}
PHOTO: FilePayload = {"name": "Holiday.png", "mimeType": "image/png", "buffer": b"png"}
LARGE_BYTES = 9 * MEBIBYTE
NOT_KEPT = "was not kept. Choose a file again."
STILL_HERE = "The file is still here. Send it again."
NEXT_PAGE_MISSING = "The next page has not opened Reload this page to go on."
READING_LIMIT_MS = 120_000
RECORD_UPLOAD = """() => document.addEventListener("htmx:beforeRequest", ({ detail }) => {
  window.upload = detail.xhr;
  window.upload.upload.addEventListener("progress", ({ loaded, total }) => {
    window.reported = [loaded, total];
  });
}, true)"""
RECORD_ANNOUNCEMENTS = """() => {
  window.announced = [];
  new MutationObserver(() => {
    window.announced.push(document.getElementById("announcer").textContent);
  }).observe(document.getElementById("announcer"), { childList: true });
}"""
FILE_CONTRAST = f"""() => {{{MEASURE_CONTRAST}
  const words = "label, .field > p, .field__error p, .file__name, .file__note, .file__tip, "
    + ".file__choose, .file__drop, .file .button";
  const shown = (item) => item.checkVisibility({{ visibilityProperty: true }});
  return [...document.querySelectorAll("#files :is(" + words + ")")].filter(shown).map((item) => [
    item.className + " " + item.textContent.trim().slice(0, 40),
    contrast(ground(item), getComputedStyle(item).color),
  ]);
}}"""
FILE_EDGES = f"""() => {{{MEASURE_CONTRAST}
  const boxes = document.querySelectorAll("#files .file:not(.on-accent, :has(:disabled))");
  return [...boxes].flatMap((box) => [box, box.parentElement].map((side) =>
    contrast(ground(side), getComputedStyle(box).borderTopColor)));
}}"""


@pytest.fixture
async def site() -> AsyncGenerator[UploadSite]:
    async with running_upload_site() as running:
        yield running


@pytest.fixture
async def page(browser: BrowserContext, site: UploadSite) -> Page:
    page = await browser.new_page()
    # Playwright starts to watch for a picker without waiting, and could miss one opened at once.
    page.on("filechooser", lambda _: None)
    await page.goto(site.url)
    return page


@pytest.fixture
def large(tmp_path: Path) -> Path:
    path = tmp_path / "Asha portfolio.pdf"
    path.write_bytes(os.urandom(LARGE_BYTES))
    return path


def field(page: Page) -> Locator:
    return page.locator("#resume")


def box(page: Page) -> Locator:
    return page.locator(".file")


def send(page: Page) -> Locator:
    return page.locator("#resume-form button[type=submit]")


async def stop_loading(page: Page) -> None:
    session = await page.context.new_cdp_session(page)
    await session.send("Page.stopLoading")


async def assert_nothing_is_chosen(page: Page) -> None:
    await expect(box(page)).to_contain_text("No file chosen")
    assert await field(page).evaluate("input => input.files.length") == 0


class UploadSpeed:
    def __init__(self, session: CDPSession) -> None:
        self.session = session

    @classmethod
    async def of(cls, page: Page) -> Self:
        return cls(await page.context.new_cdp_session(page))

    async def limit(self, bytes_per_second: int) -> None:
        speed = {"offline": False, "latency": 0, "downloadThroughput": -1}
        await self.session.send(
            "Network.emulateNetworkConditions", {**speed, "uploadThroughput": bytes_per_second}
        )

    async def lift(self) -> None:
        await self.limit(-1)


class Drag:
    def __init__(self, session: CDPSession, paths: Sequence[Path], x: float, y: float) -> None:
        self.session = session
        self.paths = paths
        self.place = {"x": x, "y": y}

    @classmethod
    async def over(cls, page: Page, target: Locator, *paths: Path) -> Self:
        place = await target.bounding_box()
        assert place
        x, y = place["x"] + place["width"] / 2, place["y"] + place["height"] / 2
        drag = cls(await page.context.new_cdp_session(page), paths, x, y)
        for step in ("dragEnter", "dragOver", "dragOver"):
            await drag.send(step)
        return drag

    async def send(self, step: Literal["dragEnter", "dragOver", "drop"]) -> None:
        data = {"items": [], "files": [str(path) for path in self.paths], "dragOperationsMask": 1}
        await self.session.send(
            "Input.dispatchDragEvent", {"type": step, **self.place, "data": data}
        )

    async def leave(self) -> None:
        self.place = {"x": -10, "y": -10}
        await self.send("dragOver")


async def start_sending(page: Page, site: UploadSite, large: Path) -> UploadSpeed:
    before = site.requests
    speed = await UploadSpeed.of(page)
    await speed.limit(MEBIBYTE // 4)
    await field(page).set_input_files(large)
    await send(page).click()
    await expect(box(page)).to_contain_text(re.compile(r"\d% sent"))

    async def reached() -> bool:
        return site.requests == before + 1

    await eventually(reached)
    return speed


async def test_a_file_is_chosen_sent_and_saved_with_the_keyboard_alone(
    page: Page, site: UploadSite
) -> None:
    site.may_read.set()
    site.may_answer.set()
    await expect(field(page)).to_have_accessible_name("Resume Choose file")
    await expect(field(page)).to_have_accessible_description("PDF or Word (.docx), up to 10 MB.")

    await page.get_by_role("button", name="Sign out").focus()
    await page.keyboard.press("Tab")
    await expect(field(page)).to_be_focused()
    await expect(box(page)).to_have_css("outline-style", "solid")
    async with page.expect_file_chooser() as opened:
        await page.keyboard.press("Enter")
    chooser = await opened.value
    assert not chooser.is_multiple()
    await chooser.set_files(SMALL)

    await expect(box(page)).to_contain_text("240 KB, not sent yet")
    await expect(field(page)).to_have_accessible_name("Resume Change")
    await expect(field(page)).to_have_accessible_description(
        "PDF or Word (.docx), up to 10 MB. Asha resume.pdf 240 KB, not sent yet"
    )
    assert site.requests == 0
    await page.keyboard.press("Tab")
    await expect(page.get_by_role("button", name="Remove")).to_be_focused()
    await expect(box(page)).to_have_css("outline-style", "none")
    await page.keyboard.press("Tab")
    await page.keyboard.press("Enter")

    await expect(page.locator("#saved")).to_be_visible()
    assert site.received == [("Asha resume.pdf", 245_760)]


@pytest.mark.parametrize("part", [".field__label", ".file__name", ".file__choose"])
async def test_the_label_and_the_whole_box_open_the_picker(page: Page, part: str) -> None:
    place = await page.locator(f"#resume-form {part}").bounding_box()
    assert place

    async with page.expect_file_chooser():
        await page.mouse.click(place["x"] + 5, place["y"] + 5)


async def test_a_file_taken_away_can_be_chosen_again(page: Page) -> None:
    await field(page).set_input_files(SMALL)
    await page.get_by_role("button", name="Remove").click()

    await assert_nothing_is_chosen(page)
    await expect(field(page)).to_be_focused()
    await expect(page.locator("#announcer")).to_have_text("The file was removed.")
    await field(page).set_input_files(SMALL)
    await expect(box(page)).to_contain_text("Asha resume.pdf")


async def test_a_picker_closed_without_a_choice_leaves_the_truth_on_screen(page: Page) -> None:
    await field(page).set_input_files(SMALL)
    await field(page).dispatch_event("cancel")
    await expect(box(page)).to_contain_text("Asha resume.pdf")

    await field(page).set_input_files([])

    await assert_nothing_is_chosen(page)


async def test_taking_a_new_file_away_shows_the_saved_one_again(
    page: Page, site: UploadSite
) -> None:
    site.saved = {"name": "First resume.pdf", "date": "3 November 2026"}
    await page.reload()
    await expect(field(page)).to_have_accessible_name("Resume Replace")
    await field(page).set_input_files(SMALL)
    await expect(box(page)).not_to_contain_text("First resume.pdf")

    await page.get_by_role("button", name="Remove").click()

    await expect(box(page)).to_contain_text("First resume.pdf")
    await expect(box(page)).to_contain_text("Saved on 3 November 2026")
    await expect(field(page)).to_have_accessible_name("Resume Replace")


@pytest.mark.parametrize(
    ("name", "kind", "size", "problem"),
    [
        ("Holiday.png", "image/png", 3, "The file has to be PDF or Word (.docx)."),
        ("Old resume.doc", "application/msword", 3, "The file has to be PDF or Word (.docx)."),
        ("Resume.pdf", PDF, 0, "The file is empty."),
        ("Resume.pdf", PDF, 10 * MEBIBYTE + 1, "The file has to be 10 MB or smaller."),
        ("Resume.pdf", PDF, 10 * MEBIBYTE, None),
        ("RESUME.PDF", "", 3, None),
        ("Resume from my drive", PDF, 3, None),
        ("Resume", "", 3, None),
    ],
)
async def test_a_file_that_cannot_be_right_is_refused_before_it_is_sent(
    page: Page, name: str, kind: str, size: int, problem: str | None
) -> None:
    await page.evaluate(
        """([name, type, size]) => {
          const chosen = new DataTransfer();
          chosen.items.add(new File([new Uint8Array(size)], name, { type }));
          const input = document.getElementById("resume");
          input.files = chosen.files;
          input.dispatchEvent(new Event("change", { bubbles: true }));
        }""",
        [name, kind, size],
    )

    if problem is None:
        await expect(page.locator("#resume-error")).to_have_count(0)
        await expect(box(page)).to_contain_text("not sent yet")
        return
    words = f"{problem} “{name}” {NOT_KEPT}"
    await assert_nothing_is_chosen(page)
    await expect(field(page)).to_have_attribute("aria-invalid", "true")
    await expect(field(page)).to_have_accessible_description(
        f"PDF or Word (.docx), up to 10 MB. {words}"
    )
    await expect(page.locator("#announcer")).to_have_text(words)
    await field(page).set_input_files(SMALL)
    await expect(page.locator("#resume-error")).to_have_count(0)
    await expect(field(page)).not_to_have_attribute("aria-invalid", "true")


async def test_a_refusal_reads_the_same_from_the_browser_and_from_the_server(
    page: Page, site: UploadSite
) -> None:
    error = page.locator(".field__error")
    await field(page).set_input_files(PHOTO)
    before = (await error.inner_text(), await error.locator("..").evaluate("e => e.className"))
    site.answer = "refuse"
    site.may_read.set()
    site.may_answer.set()

    await field(page).set_input_files({**SMALL, "name": "Holiday.png.pdf"})
    await send(page).click()

    await expect(error).to_contain_text(f"“Holiday.png.pdf” {NOT_KEPT}")
    after = (await error.inner_text(), await error.locator("..").evaluate("e => e.className"))
    assert (after[0].replace(".png.pdf", ".png"), after[1]) == before
    await assert_nothing_is_chosen(page)
    await expect(field(page)).to_be_focused()
    site.answer = "save"
    await field(page).set_input_files(SMALL)
    await expect(error).to_have_count(0)
    await after_the_quiet_moment(page)
    await send(page).click()
    await expect(page.locator("#saved")).to_be_visible()


async def test_an_upload_shows_what_was_sent_and_then_that_it_is_read(
    page: Page, site: UploadSite, large: Path
) -> None:
    await page.evaluate(RECORD_ANNOUNCEMENTS)
    await page.evaluate(RECORD_UPLOAD)
    speed = await start_sending(page, site, large)
    progress = page.locator("progress")
    await expect(progress).to_be_visible()
    shown, reported = await page.evaluate(
        """() => {
          const { value, max } = document.querySelector("progress");
          return [[value, max], window.reported];
        }"""
    )
    assert shown == reported
    assert 0 < shown[0] < shown[1]
    await expect(field(page)).to_be_disabled()
    await expect(send(page)).to_have_accessible_name("Sending")

    await page.get_by_role("button", name="Stop sending").focus()
    site.may_read.set()
    await speed.lift()

    await expect(box(page)).to_contain_text("Sent. Reading it now.")
    await expect(progress).to_be_hidden()
    await expect(page.get_by_role("button", name="Stop sending")).to_be_hidden()
    await expect(page.locator("#resume-file")).to_be_focused()
    await expect(send(page)).to_have_attribute("aria-disabled", "true")
    await expect(send(page)).to_have_accessible_name("Reading")
    site.may_answer.set()
    await expect(page.locator("#saved")).to_be_visible()
    assert site.received == [("Asha portfolio.pdf", LARGE_BYTES)]
    assert await page.evaluate("window.announced") == [
        "Asha portfolio.pdf, 9 MB, not sent yet",
        "Sending",
        "Sent. Reading it now.",
    ]


async def test_a_browser_that_reports_the_end_only_with_the_answer_shows_the_reading(
    page: Page, site: UploadSite
) -> None:
    await page.evaluate(
        """() => document.addEventListener("htmx:beforeRequest", ({ detail }) => {
          detail.xhr.upload.addEventListener("load", (event) => event.stopImmediatePropagation());
        }, true)"""
    )
    site.may_read.set()
    await field(page).set_input_files(SMALL)
    await send(page).click()

    await expect(box(page)).to_contain_text("Sent. Reading it now.")
    await expect(send(page)).to_have_accessible_name("Reading")


async def test_a_file_that_has_arrived_may_be_read_for_longer_than_it_may_stand_still(
    page: Page, site: UploadSite, large: Path
) -> None:
    await page.evaluate(RECORD_UPLOAD)
    speed = await start_sending(page, site, large)
    limit: float = await page.evaluate("window.upload.timeout")
    assert ANSWER_LIMIT_MS <= limit < READING_LIMIT_MS

    site.may_read.set()
    await speed.lift()

    await expect(box(page)).to_contain_text("Sent. Reading it now.")
    assert await page.evaluate("window.upload.timeout") >= READING_LIMIT_MS
    await page.evaluate("window.upload.timeout = 1")
    await expect(page.locator("#resume-error")).to_contain_text(
        "The file was sent, but no answer came back."
    )
    await expect(send(page)).to_have_accessible_name("Send resume")
    await speed.limit(MEBIBYTE // 4)
    await send(page).click()
    await expect(send(page)).to_have_accessible_name("Sending")


@pytest.mark.parametrize("next_page", ["held", "empty"])
@pytest.mark.parametrize(("answer", "note"), [("redirect", "sent"), ("expired", "not sent yet")])
async def test_an_upload_is_free_again_when_the_next_page_does_not_open(
    page: Page,
    site: UploadSite,
    next_page: Literal["held", "empty"],
    answer: Literal["redirect", "expired"],
    note: str,
) -> None:
    await page.clock.install()
    site.answer, site.next_page = answer, next_page
    site.may_read.set()
    await field(page).set_input_files(SMALL)
    await send(page).click()
    await expect(box(page)).to_contain_text("Reading it now")
    async with page.expect_request("**/next"):
        site.may_answer.set()
    await stop_loading(page)

    await page.clock.fast_forward(29_000)
    await expect(box(page)).to_contain_text("Reading it now")
    await expect(send(page)).to_have_accessible_name("Reading")
    await expect(send(page)).to_have_attribute("aria-disabled", "true")
    await page.clock.fast_forward(1_000)

    await expect(page.get_by_role("alert")).to_have_text(NEXT_PAGE_MISSING)
    await expect(page.locator(".file__note")).to_have_text(f"240 KB, {note}")
    await expect(field(page)).to_be_enabled()
    await expect(send(page)).to_have_accessible_name("Send resume")
    await expect(send(page)).not_to_have_attribute("aria-disabled", "true")

    site.may_read.clear()
    site.may_answer.clear()
    await send(page).click()
    await expect(send(page)).to_have_attribute("aria-disabled", "true")
    await expect(page.locator("#notices")).to_be_empty()
    await expect(page.locator("#notices")).to_be_hidden()


async def test_nobody_is_told_to_reload_while_another_form_is_being_sent(
    page: Page, site: UploadSite
) -> None:
    await page.clock.install()
    site.answer, site.next_page = "redirect", "empty"
    site.may_read.set()
    site.may_answer.set()
    await page.route("**/logout", lambda route: route.fulfill(status=204))
    await field(page).set_input_files(SMALL)
    async with page.expect_request("**/next"):
        await send(page).click()
    await page.clock.fast_forward(20_000)
    async with page.expect_request("**/logout"):
        await page.get_by_role("button", name="Sign out").click()

    await page.clock.fast_forward(10_000)

    await expect(page.locator(".file__note")).to_have_text("240 KB, sent")
    await expect(page.get_by_role("button", name="Signing out")).to_be_visible()
    await expect(page.locator("#notices")).to_be_empty()


@pytest.mark.parametrize("ending", ["mouseup", "dragend"])
async def test_a_held_mouse_does_not_take_a_new_error_away(
    page: Page, site: UploadSite, ending: str
) -> None:
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route("**/upload", hold)
    await field(page).set_input_files(PHOTO)
    await field(page).set_input_files(SMALL)
    async with page.expect_request("**/upload"):
        await send(page).click()
    await page.locator("h1").hover()
    await page.mouse.down()
    await held[0].abort()
    error = page.locator("#resume-error")
    await expect(error).to_contain_text(STILL_HERE)

    if ending == "dragend":
        await page.evaluate(
            "document.body.dispatchEvent(new DragEvent('dragend', {bubbles: true}))"
        )
    await page.mouse.up()
    await page.locator("h1").click()
    await page.evaluate("() => new Promise((resolve) => setTimeout(resolve))")

    await expect(error).to_have_count(1)
    await expect(field(page)).to_have_attribute("aria-invalid", "true")


async def test_sending_with_the_keyboard_under_a_held_mouse_takes_the_old_error_away(
    page: Page,
) -> None:
    await field(page).set_input_files(PHOTO)
    await page.locator("h1").hover()
    await page.mouse.down()
    await field(page).set_input_files(SMALL)
    await expect(page.locator("#resume-error")).to_have_count(1)

    await send(page).press("Enter")

    await expect(send(page)).to_have_attribute("aria-disabled", "true")
    await expect(page.locator("#resume-error")).to_have_count(0)


async def test_a_link_dragged_during_an_upload_does_not_cost_the_error(page: Page) -> None:
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route("**/upload", hold)
    await page.evaluate(
        "() => document.addEventListener('dragend', () => { window.dragged = true; })"
    )
    await field(page).set_input_files(SMALL)
    async with page.expect_request("**/upload"):
        await send(page).click()
    await page.get_by_role("link", name="Overview").hover()
    await page.mouse.down()
    await page.mouse.move(400, 300, steps=5)
    await page.mouse.up()
    await page.wait_for_function("window.dragged")
    await held[0].abort()
    await expect(page.locator("#resume-error")).to_contain_text(STILL_HERE)

    await page.locator("h1").click()
    await page.evaluate("() => new Promise((resolve) => setTimeout(resolve))")

    await expect(page.locator("#resume-error")).to_have_count(1)


async def test_a_wrong_choice_made_under_a_held_mouse_keeps_its_one_error(page: Page) -> None:
    await page.locator("h1").hover()
    await page.mouse.down()
    await field(page).set_input_files(PHOTO)
    await field(page).set_input_files(PHOTO)
    await expect(page.locator("#resume-error")).to_have_count(1)

    await page.mouse.up()
    await page.evaluate("() => new Promise((resolve) => setTimeout(resolve))")

    await expect(page.locator("#resume-error")).to_have_count(1)
    await expect(field(page)).to_have_attribute("aria-invalid", "true")


async def test_progress_that_is_not_known_shows_no_bar(page: Page) -> None:
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route("**/upload", hold)
    await page.evaluate(
        """() => document.addEventListener("htmx:beforeRequest", ({ detail }) => {
          for (const name of ["progress", "load"]) {
            detail.xhr.upload.addEventListener(name, (event) => event.stopImmediatePropagation());
          }
        }, true)"""
    )
    await field(page).set_input_files(SMALL)
    await send(page).click()

    await expect(page.locator(".file__note")).to_have_text("Sending")
    await expect(page.locator("progress")).to_be_hidden()
    await expect(page.locator(".file__busy")).to_be_visible()
    await expect(page.get_by_role("button", name="Stop sending")).to_be_visible()


async def test_an_upload_can_be_stopped_and_sent_again(
    page: Page, site: UploadSite, large: Path
) -> None:
    speed = await start_sending(page, site, large)
    await page.get_by_role("button", name="Stop sending").press("Enter")

    await expect(box(page)).to_contain_text("9 MB, not sent yet")
    await expect(field(page)).to_be_focused()
    await expect(field(page)).to_be_enabled()
    await expect(page.locator("#announcer")).to_have_text("Stopped. The file was not sent.")
    await expect(page.locator(".field__error, .notice")).to_have_count(0)
    assert site.received == []

    await speed.lift()
    site.may_read.set()
    site.may_answer.set()
    await send(page).click()
    await expect(page.locator("#saved")).to_be_visible()
    assert site.received == [("Asha portfolio.pdf", LARGE_BYTES)]


async def test_a_lost_connection_keeps_the_file_and_offers_to_try_again(
    browser: BrowserContext, site: UploadSite, large: Path
) -> None:
    async with TcpLink("127.0.0.1", site.port) as link:
        page = await browser.new_page()
        await page.goto(f"http://127.0.0.1:{link.port}")
        speed = await start_sending(page, site, large)

        link.cut()

        words = f"The connection was lost before the file arrived. {STILL_HERE}"
        await expect(page.locator("#announcer")).to_have_text(words)
        await expect(field(page)).to_have_accessible_description(
            f"PDF or Word (.docx), up to 10 MB. {words} Asha portfolio.pdf 9 MB, not sent yet"
        )
        await expect(send(page)).to_be_focused()
        await expect(send(page)).to_have_accessible_name("Send resume")
        await expect(page.locator("#notices")).to_be_empty()

        await link.restore()
        await page.keyboard.press("Enter")
        await expect(box(page)).to_contain_text(re.compile(r"\d% sent"))
        await expect(page.locator("#resume-error")).to_have_count(0)
        await expect(field(page)).not_to_have_attribute("aria-invalid", "true")
        await speed.lift()
        site.may_read.set()
        site.may_answer.set()
        await expect(page.locator("#saved")).to_be_visible()


async def test_a_connection_lost_while_the_file_is_read_does_not_claim_that_it_failed(
    browser: BrowserContext, site: UploadSite
) -> None:
    async with TcpLink("127.0.0.1", site.port) as link:
        page = await browser.new_page()
        await page.goto(f"http://127.0.0.1:{link.port}")
        site.may_read.set()
        await field(page).set_input_files(SMALL)
        await send(page).click()
        await expect(box(page)).to_contain_text("Reading it now")

        link.cut()

        await expect(page.locator("#resume-error")).to_contain_text(
            "Reload this page and check before you send it again."
        )
        await expect(box(page)).not_to_contain_text("not sent yet")


async def test_a_slow_upload_may_take_longer_than_an_answer(
    page: Page, site: UploadSite, large: Path
) -> None:
    await page.evaluate("htmx.config.timeout = 1500")
    await (await UploadSpeed.of(page)).limit(3 * MEBIBYTE)
    site.may_read.set()
    site.may_answer.set()
    await field(page).set_input_files(large)
    started: float = await page.evaluate("performance.now()")
    await send(page).click()

    await expect(page.locator("#saved")).to_be_visible(timeout=30_000)
    assert await page.evaluate("performance.now()") - started > 2_000


async def test_an_upload_that_stands_still_is_given_up(page: Page) -> None:
    await page.evaluate("htmx.config.timeout = 1500")
    await (await UploadSpeed.of(page)).limit(1)
    await field(page).set_input_files(SMALL)
    await send(page).click()

    await expect(page.locator("#resume-error")).to_contain_text(STILL_HERE)


async def test_a_file_changed_after_it_was_chosen_has_to_be_chosen_again(
    page: Page, tmp_path: Path
) -> None:
    path = tmp_path / "Asha resume.pdf"
    path.write_bytes(b"%PDF first")
    await field(page).set_input_files(path)
    path.write_bytes(b"%PDF second and longer")
    os.utime(path, (1, 1))
    await send(page).click()

    await expect(page.locator("#resume-error")).to_contain_text("changed or moved")
    await expect(page.locator("#resume-error")).to_contain_text(NOT_KEPT)
    await assert_nothing_is_chosen(page)


async def test_a_server_problem_leaves_the_file_where_it_was(page: Page, site: UploadSite) -> None:
    site.answer = "fail"
    site.may_read.set()
    site.may_answer.set()
    await field(page).set_input_files(SMALL)
    await send(page).click()

    await expect(page.get_by_role("alert")).to_contain_text("Try again in a moment.")
    await expect(box(page)).to_contain_text("240 KB, not sent yet")
    await expect(field(page)).to_be_enabled()


async def test_after_an_upload_the_way_back_does_not_show_the_file_as_unsent(
    page: Page, site: UploadSite
) -> None:
    site.answer = "redirect"
    site.may_read.set()
    site.may_answer.set()
    await field(page).set_input_files(SMALL)
    await send(page).click()
    await page.wait_for_url(f"{site.url}/next")

    await page.go_back()

    await expect(box(page)).to_be_visible()
    await expect(box(page)).not_to_contain_text("not sent yet")
    await expect(send(page)).not_to_have_attribute("aria-disabled", "true")


# The browser of the suite keeps no page for the way back, so the test sends the event itself.
async def test_a_page_restored_as_it_was_left_does_not_go_on_reading(
    page: Page, site: UploadSite
) -> None:
    site.answer, site.next_page = "redirect", "held"
    site.may_read.set()
    await field(page).set_input_files(SMALL)
    await send(page).click()
    await expect(box(page)).to_contain_text("Reading it now")
    async with page.expect_request("**/next"):
        site.may_answer.set()
    await stop_loading(page)

    await page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"
    )

    await expect(page.locator(".file__note")).to_have_text("240 KB")
    await expect(field(page)).to_be_enabled()
    await expect(send(page)).to_have_accessible_name("Send resume")
    await expect(send(page)).not_to_have_attribute("aria-disabled", "true")


@pytest.mark.parametrize(
    ("chosen", "shown"), [(SMALL, "240 KB, not sent yet"), (PHOTO, "No file chosen")]
)
async def test_a_file_chosen_while_the_page_still_loads_is_treated_like_any_other(
    browser: BrowserContext, site: UploadSite, chosen: FilePayload, shown: str
) -> None:
    page = await browser.new_page()
    may_load = asyncio.Event()

    async def hold(route: Route) -> None:
        await may_load.wait()
        await route.continue_()

    await page.route("**/upload.js", hold)
    await page.goto(site.url, wait_until="commit")
    await field(page).set_input_files(chosen)

    may_load.set()

    await expect(box(page)).to_contain_text(shown)
    await expect(page.locator("#resume-error")).to_have_count(1 if chosen is PHOTO else 0)


async def test_a_plain_upload_stays_busy_for_as_long_as_it_takes(
    browser: BrowserContext, site: UploadSite
) -> None:
    page = await browser.new_page()
    await page.clock.install()
    await page.route("**/vendor/*.js", lambda route: route.abort())
    await page.add_init_script(
        "window.addEventListener('submit', (event) => event.preventDefault())"
    )
    await page.goto(site.url)
    await field(page).set_input_files(SMALL)
    await send(page).click()

    await page.clock.fast_forward(120_000)

    await expect(send(page)).to_have_accessible_name("Sending")
    await expect(send(page)).to_have_attribute("aria-disabled", "true")


async def test_without_javascript_a_file_is_chosen_refused_and_sent(site: UploadSite) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 640}
        )
        page = await context.new_page()
        site.answer = "refuse"
        site.may_read.set()
        site.may_answer.set()
        await page.goto(site.url)
        await expect(field(page)).to_have_css("opacity", "1")
        await expect(page.locator(".file__choose, .file .button >> visible=true")).to_have_count(0)
        await field(page).set_input_files(SMALL)
        await send(page).click()

        await expect(page.locator("#resume-error")).to_contain_text(NOT_KEPT)
        await expect(field(page)).to_be_focused()
        site.answer = "save"
        await field(page).set_input_files(SMALL)
        await send(page).click()
        await expect(page.locator("#saved")).to_be_visible()
        assert site.received == [("Asha resume.pdf", 245_760)] * 2
        await chromium.close()


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("<img src=x onerror=alert(1)>.pdf", "<img src=x onerror=alert(1)>.pdf"),
        ("resume\u202efdp.exe.pdf", "resumefdp.exe.pdf"),
        ("a" * 251 + ".pdf", "a" * 251 + ".pdf"),
        ("سيرة ذاتية.pdf", "سيرة ذاتية.pdf"),
    ],
)
async def test_a_strange_file_name_is_only_text(
    page: Page, site: UploadSite, name: str, shown: str
) -> None:
    await page.set_viewport_size({"width": 320, "height": 640})
    await field(page).set_input_files({**SMALL, "name": name})
    await expect(page.locator(".file__name")).to_have_text(shown)
    assert await page.evaluate(SIDEWAYS) == 0
    assert await page.evaluate(STICKING_OUT) == []

    site.answer = "refuse"
    site.may_read.set()
    site.may_answer.set()
    await send(page).click()

    await expect(page.locator("#resume-error")).to_contain_text(f"“{shown}” {NOT_KEPT}")
    assert await page.evaluate(SIDEWAYS) == 0
    await expect(page.locator("#resume-form img")).to_have_count(0)


async def test_a_file_can_be_dropped_on_the_box_and_nowhere_else(
    page: Page, tmp_path: Path
) -> None:
    path = tmp_path / "Asha resume.pdf"
    path.write_bytes(b"%PDF")
    address = page.url
    dragging = page.locator(".file--dragging")
    await page.evaluate(
        """() => {
          window.dropped = 0;
          document.addEventListener("drop", () => { window.dropped += 1; });
        }"""
    )

    async def drop(target: Locator) -> None:
        inside = await target.evaluate("item => item.closest('.file') !== null")
        drag = await Drag.over(page, target, path)
        await expect(dragging).to_have_count(1 if inside else 0)
        await drag.send("drop")
        await expect(dragging).to_have_count(0)

    await drop(page.locator("h1"))
    await assert_nothing_is_chosen(page)
    assert await page.evaluate("window.dropped") == 0
    assert page.url == address

    await drop(page.locator(".file__name"))
    await expect(box(page)).to_contain_text("Asha resume.pdf")
    await page.get_by_role("button", name="Remove").click()
    await field(page).set_input_files(SMALL)
    await drop(page.get_by_role("button", name="Remove"))
    await expect(box(page)).to_contain_text("1 KB, not sent yet")
    assert page.url == address


async def test_a_file_dragged_out_of_the_window_leaves_the_box_as_it_was(
    page: Page, tmp_path: Path
) -> None:
    path = tmp_path / "Asha resume.pdf"
    path.write_bytes(b"%PDF")
    drag = await Drag.over(page, page.locator(".file__name"), path)
    await expect(page.locator(".file--dragging")).to_have_count(1)

    await drag.leave()

    await expect(page.locator(".file--dragging")).to_have_count(0)
    await assert_nothing_is_chosen(page)


@pytest.mark.parametrize(
    ("names", "words"),
    [
        (("One.pdf", "Two.pdf"), "Only one file can be sent. Drop or choose one file."),
        (("My folder",), "A folder cannot be sent. Drop or choose the file that is in it."),
    ],
)
async def test_a_drop_that_is_not_one_file_is_explained_and_keeps_the_choice(
    page: Page, tmp_path: Path, names: tuple[str, ...], words: str
) -> None:
    paths = [tmp_path / name for name in names]
    for path in paths:
        if path.suffix:
            path.write_bytes(b"%PDF")
        else:
            path.mkdir()
    await field(page).set_input_files(SMALL)

    for _ in range(2):
        drag = await Drag.over(page, page.locator(".file__name"), *paths)
        await drag.send("drop")

        await expect(page.locator("#resume-error")).to_have_count(1)
        await expect(page.locator("#announcer")).to_have_text(words)
        await expect(field(page)).to_have_accessible_description(
            f"PDF or Word (.docx), up to 10 MB. {words} Asha resume.pdf 240 KB, not sent yet"
        )
        assert await field(page).evaluate("input => input.files[0].name") == "Asha resume.pdf"

    await field(page).set_input_files(SMALL)
    await expect(page.locator("#resume-error")).to_have_count(0)


async def test_the_file_field_is_readable_on_every_ground(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")

    words: list[tuple[str, float]] = await page.evaluate(FILE_CONTRAST)
    edges: list[float] = await page.evaluate(FILE_EDGES)

    assert len(words) > 200
    assert len(edges) > 80
    assert [item for item in words if item[1] < READABLE_TEXT] == []
    assert min(edges) >= VISIBLE_EDGE


@pytest.mark.parametrize("ground", ["page", "on-attention"])
async def test_the_gallery_shows_what_a_pointer_and_the_keyboard_do_to_the_box(
    browser: BrowserContext, quiet_app: RunningApp, ground: str
) -> None:
    look = """box => [box, box.querySelector(".file__choose")].flatMap((item) => {
      const style = getComputedStyle(item);
      return [style.backgroundColor, style.borderColor, style.outlineStyle, style.outlineColor];
    })"""
    page = await browser.new_page()
    await page.emulate_media(reduced_motion="reduce")
    await page.goto(f"{quiet_app.url}/gallery")

    def sample(name: str) -> Locator:
        return page.locator(".file", has=page.locator(f"#light-{ground}-file-{name}"))

    rest = await sample("empty").evaluate(look)
    await sample("empty").hover()
    assert await sample("empty").evaluate(look) == await sample("hover").evaluate(look) != rest
    await page.mouse.move(0, 0)
    await sample("empty").locator("input").focus()
    assert await sample("empty").evaluate(look) == await sample("focus").evaluate(look) != rest


async def test_a_phone_gets_big_targets_and_no_word_about_dropping(quiet_app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(
            has_touch=True, is_mobile=True, viewport={"width": 320, "height": 640}
        )
        page = await context.new_page()
        await page.goto(f"{quiet_app.url}/gallery")
        targets = page.locator("#files :is(.file__choose, .file .button, .file__input)")
        sizes: list[list[float]] = await targets.evaluate_all(
            """items => items.filter((item) => item.offsetWidth)
              .map((item) => [item.offsetWidth, item.offsetHeight])"""
        )

        assert len(sizes) > 100
        assert min(min(size) for size in sizes) >= 44
        await expect(page.locator(".file__tip >> visible=true")).to_have_count(0)
        await chromium.close()


async def test_the_upload_fits_a_phone_with_text_twice_as_large(
    browser: BrowserContext, site: UploadSite, large: Path
) -> None:
    page = await browser.new_page()
    await page.set_viewport_size({"width": 320, "height": 640})
    await page.goto(site.url)
    await page.evaluate(TWICE_AS_LARGE)

    async def assert_it_fits() -> None:
        assert await page.evaluate(SIDEWAYS) == 0
        assert await page.evaluate(STICKING_OUT) == []

    await assert_it_fits()
    await field(page).set_input_files(PHOTO)
    await assert_it_fits()
    speed = await start_sending(page, site, large)
    await assert_it_fits()
    site.may_read.set()
    await speed.lift()
    await expect(box(page)).to_contain_text("Reading it now")
    await assert_it_fits()


async def test_forced_colours_and_still_motion_keep_the_states_apart(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.emulate_media(forced_colors="active", reduced_motion="reduce")
    await page.goto(f"{quiet_app.url}/gallery")

    def sample(name: str) -> Locator:
        return page.locator(".file", has=page.locator(f"#light-page-file-{name}"))

    await expect(sample("dragging")).to_have_css("border-top-width", "2px")
    await expect(sample("wrong")).to_have_css("border-top-width", "2px")
    await expect(sample("empty")).to_have_css("border-top-width", "1px")
    await expect(sample("sending").locator("progress")).to_have_css("border-top-width", "1px")
    colour = "item => getComputedStyle(item).color"
    name = await sample("chosen").locator(".file__name").evaluate(colour)
    assert await sample("sending").locator(".file__name").evaluate(colour) == name
    await expect(sample("reading").locator(".file__busy .icon")).to_have_css(
        "animation-duration", "0s"
    )
