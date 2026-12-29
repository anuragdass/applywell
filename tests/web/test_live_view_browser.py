import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

import pytest
from playwright.async_api import Browser, FloatRect, Page, Route, expect
from sqlalchemy import delete

from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.models import AccountSessionRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.profile import FullName
from applywell.services.application_sending import SendingTools
from applywell.services.attended_sending import attend_application
from applywell.services.profile import save_user_fact
from tests.conftest import eventually
from tests.db.test_submissions import approve_as_shown, claim, only, shown
from tests.practice_form import Answer
from tests.services.test_application_sending import (
    EXTRA,
    SHOWN,
    Employer,
    PracticeBrowser,
    employer,
    prepared,
    tools,
)
from tests.services.test_attended_sending import patient
from tests.web.conftest import RunningApp
from tests.web.test_applications import path
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

__all__ = ["employer", "patient", "tools"]

pytestmark = pytest.mark.timeout(90)

MIN_GAP = 16
PLACES = """() => Object.fromEntries([...document.querySelectorAll("input, button")].map(
  (item) => [item.id || item.type, item.getBoundingClientRect().toJSON()]))"""

PASTE = """text => {
  const data = new DataTransfer();
  data.setData("text/plain", text);
  document.activeElement.dispatchEvent(
    new ClipboardEvent("paste", { clipboardData: data, bubbles: true }));
}"""


@dataclass(frozen=True)
class Employment:
    """An application that waits for the person, and the browser in which its page opens."""

    app: RunningApp
    database: Database
    tools: SendingTools
    employer: Employer
    wanted: WantedJob
    browser: Browser

    @property
    def screen(self) -> str:
        return f"{path(self.wanted)}/live"

    @asynccontextmanager
    async def working(self) -> AsyncGenerator[None]:
        """What the browser worker does with it."""
        async with asyncio.TaskGroup() as group:
            claimed = await claim(self.database, self.wanted)
            group.create_task(attend_application(claimed, self.tools))
            yield

    async def page_inside(self) -> Page:
        async def opened() -> bool:
            return any(context.pages for context in self.browser.contexts)

        await eventually(opened, 20)
        [page] = [page for context in self.browser.contexts for page in context.pages]
        return page

    async def has_been_refused(self) -> None:
        async def refused_and_open_again() -> bool:
            record = await only(self.database)
            return record.begun_at is not None and record.state == "approved"

        await eventually(refused_and_open_again, 20)

    async def state(self) -> str | None:
        return (await shown(self.database, self.wanted)).submission


@pytest.fixture
async def job(
    app: RunningApp, database: Database, patient: SendingTools, employer: Employer
) -> Employment:
    await app.complete_setup()
    wanted = await prepared(database, patient, await app.create_account())
    assert await approve_as_shown(database, wanted, attended=True)
    employer.practice.parts = [SHOWN, EXTRA]
    assert isinstance(patient.browsers, PracticeBrowser)
    return Employment(app, database, patient, employer, wanted, patient.browsers.browser)


async def sees_the_page(page: Page) -> None:
    await expect(page.locator("#live-page")).to_be_visible(timeout=20_000)


async def as_wide_as_the_screen(page: Page, inside: Page) -> None:
    async def fits() -> bool:
        room = await page.locator("#live").evaluate("item => item.clientWidth")
        size = inside.viewport_size
        return size is not None and size["width"] == max(room, 320)

    await eventually(fits, 10)
    await page.wait_for_function(
        "width => document.getElementById('live-page').width === width",
        arg=inside.viewport_size and inside.viewport_size["width"],
    )


async def on_screen(page: Page, inside: Page, name: str) -> tuple[float, float]:
    """Where the person sees what stands on the page of the employer."""
    places: dict[str, FloatRect] = await inside.evaluate(PLACES)
    canvas = await page.locator("#live-page").bounding_box()
    size = inside.viewport_size
    assert canvas
    assert size
    place, scale = places[name], canvas["width"] / size["width"]
    return (
        canvas["x"] + (place["x"] + place["width"] / 2) * scale,
        canvas["y"] + (place["y"] + place["height"] / 2) * scale,
    )


async def test_a_person_finishes_an_application_with_the_mouse(
    chromium: Browser, job: Employment
) -> None:
    page = await open_signed_in(chromium, job.app, job.screen)
    await expect(page.get_by_text("is being opened and filled in")).to_be_visible()
    async with job.working():
        await sees_the_page(page)
        await expect(page.get_by_text("is being opened and filled in")).to_be_hidden()
        inside = await job.page_inside()
        await as_wide_as_the_screen(page, inside)
        await page.mouse.click(*await on_screen(page, inside, "question_7"))
        await page.evaluate(PASTE, "Al\n")
        await page.keyboard.press("Backspace")
        await page.keyboard.type("der")
        await expect(inside.locator("#question_7")).to_have_value("Alder")
        await page.mouse.click(*await on_screen(page, inside, "submit"))
        await page.wait_for_url(f"**{path(job.wanted)}", timeout=20_000)

    await expect(page.get_by_role("heading", name="Sent", exact=True)).to_be_visible()
    [arrived] = job.employer.practice.applications
    assert json.loads(arrived)["job_application"] == {"first_name": "Asha", "question_7": "Alder"}
    await page.close()


async def test_a_code_is_entered_with_the_keyboard_alone(
    chromium: Browser, job: Employment
) -> None:
    job.employer.practice.answer = Answer(
        422, {"code": "captcha-failed", "security_code_recipient": "asha@example.org"}
    )
    page = await open_signed_in(chromium, job.app, job.screen)

    async with job.working():
        await sees_the_page(page)
        await tab_to(page, page.locator("#live-page"))
        await page.keyboard.press("Shift+Tab")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Tab")
        await page.keyboard.type("Alder")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await job.has_been_refused()
        job.employer.practice.answer = Answer()

        await page.keyboard.press("Escape")
        typed = page.get_by_role("textbox", name="Type into the page")
        await expect(typed).to_be_focused()
        await page.keyboard.type("AB12CD34")
        await page.keyboard.press("Enter")
        await expect(typed).to_have_value("")
        await page.get_by_role("button", name="Next field").press("Enter")
        await tab_to(page, page.locator("#live-page"))
        await page.keyboard.press("Enter")
        await page.wait_for_url(f"**{path(job.wanted)}", timeout=20_000)

    assert await job.state() == "sent"
    assert b'"security-input-7":"4"' in job.employer.practice.applications[1]
    await page.close()


async def test_a_person_finishes_an_application_on_a_phone(
    chromium: Browser, job: Employment
) -> None:
    job.employer.practice.parts = [
        SHOWN,
        *({**EXTRA, "id": f"question_{number}", "required": False} for number in range(20, 40)),
        EXTRA,
    ]
    context = await chromium.new_context(
        viewport={"width": 390, "height": 760}, has_touch=True, is_mobile=True
    )
    signed_in = await open_signed_in(chromium, job.app, "/")
    await context.add_cookies(
        [
            {"name": one["name"], "value": one["value"], "url": job.app.url}
            for one in await signed_in.context.cookies()
        ]
    )
    page = await context.new_page()
    await page.goto(f"{job.app.url}{job.screen}")
    async with job.working():
        await sees_the_page(page)
        inside = await job.page_inside()
        await as_wide_as_the_screen(page, inside)
        await page.locator("#live-page").scroll_into_view_if_needed()
        box = await page.locator("#live-page").bounding_box()
        assert box
        touch = await context.new_cdp_session(page)
        x, bottom = box["x"] + 30, box["y"] + box["height"] - 20
        while await inside.evaluate("window.scrollY + innerHeight < document.body.scrollHeight"):
            await touch.send(
                "Input.synthesizeScrollGesture", {"x": x, "y": bottom, "yDistance": -300}
            )
        await page.touchscreen.tap(*await on_screen(page, inside, "question_7"))
        await expect(inside.locator("#question_7")).to_be_focused()
        await page.get_by_role("textbox", name="Type into the page").fill("Aldérs")
        await page.get_by_role("button", name="Type it").tap()
        await page.get_by_role("button", name="Erase a letter").tap()
        await expect(inside.locator("#question_7")).to_have_value("Aldér")
        await page.touchscreen.tap(*await on_screen(page, inside, "submit"))
        await page.wait_for_url(f"**{path(job.wanted)}", timeout=20_000)

    assert await job.state() == "sent"
    await context.close()
    await signed_in.close()


async def test_coming_back_to_the_screen_shows_the_page_again(
    chromium: Browser, job: Employment
) -> None:
    page = await open_signed_in(chromium, job.app, job.screen)
    async with job.working():
        await sees_the_page(page)
        await page.goto(f"{job.app.url}{path(job.wanted)}")
        await page.get_by_role("link", name="Go to the page").click()
        await sees_the_page(page)
        await page.get_by_role("button", name="Stop without sending").click()
        await expect(page.get_by_text("not sent until you approve it again")).to_be_visible()

    assert await job.state() is None
    await page.close()


@pytest.mark.parametrize(
    ("width", "height", "text_size"), [(320, 256, "100%"), (390, 844, "200%"), (1440, 900, "100%")]
)
async def test_a_page_that_can_no_longer_be_sent_says_so_wherever_the_person_is_on_it(
    chromium: Browser, job: Employment, width: int, height: int, text_size: str
) -> None:
    page = await open_signed_in(chromium, job.app, job.screen)
    await page.set_viewport_size({"width": width, "height": height})
    await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
    async with job.working():
        await sees_the_page(page)
        await page.locator("#live-typing").scroll_into_view_if_needed()
        await save_user_fact(
            job.wanted.account_id, FullName(name="Robin Reed"), database=job.database
        )

        told = page.get_by_text("Your answers are looked at again first")
        await expect(told).to_be_in_viewport()
        for gone in ("#live-page", "#live-typing", "#live-help"):
            await expect(page.locator(gone)).to_be_hidden()
        assert await page.evaluate(SIDEWAYS) == 0
        await page.get_by_role("button", name="Stop without sending").click()
        await page.wait_for_url(f"**{path(job.wanted)}*")
    await page.close()


async def test_a_screen_opened_on_the_explanation_stays_at_its_top(
    chromium: Browser, job: Employment
) -> None:
    page = await open_signed_in(chromium, job.app, "/")
    await page.set_viewport_size({"width": 320, "height": 568})
    async with job.database.unit_of_work() as session:
        await set_paused(session, job.wanted.account_id, paused=True)
    await save_user_fact(job.wanted.account_id, FullName(name="Robin Reed"), database=job.database)
    async with page.expect_response("**/live/state"):
        await page.goto(f"{job.app.url}{job.screen}")
    told = page.locator(".live__outdated")
    await expect(told).to_be_visible()
    await page.wait_for_function("document.querySelector('.htmx-request') === null")
    pause = await page.get_by_text("is paused, so no page is opened").bounding_box()
    explanation = await told.bounding_box()

    assert await page.evaluate("window.scrollY") == 0
    assert pause
    assert explanation
    assert explanation["y"] - (pause["y"] + pause["height"]) >= MIN_GAP
    await page.close()


async def test_a_session_that_ended_leads_from_the_page_to_the_sign_in(
    chromium: Browser, job: Employment
) -> None:
    page = await open_signed_in(chromium, job.app, job.screen)
    async with job.working():
        await sees_the_page(page)
        async with job.database.unit_of_work() as session:
            await session.execute(delete(AccountSessionRecord))
        async with page.expect_response("**/hand") as acted:
            await page.locator("#live-page").hover()
        refused = await acted.value
        job.app.context.broker.close_account(job.wanted.account_id)

        await expect(page).to_have_url(f"{job.app.url}/login?expired=1")
        await expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()

    assert refused.status == 401
    await page.close()


async def test_two_pieces_of_news_lead_to_the_next_page_once(
    chromium: Browser, job: Employment
) -> None:
    page = await open_signed_in(chromium, job.app, job.screen)
    visits: list[str] = []

    async def ended(route: Route) -> None:
        await route.fulfill(status=204, headers={"HX-Redirect": path(job.wanted)})

    async def arrive_late(route: Route) -> None:
        visits.append(route.request.url)
        await asyncio.sleep(1)
        await route.fallback()

    await page.route("**/live/state", ended)
    await page.route(f"**{path(job.wanted)}", arrive_late)
    await page.evaluate(
        """() => {
          htmx.trigger("#live-state", "sse:applications");
          htmx.trigger("#live-state", "sse:applications");
        }"""
    )
    await page.wait_for_url(f"**{path(job.wanted)}")

    assert len(visits) == 1
    await page.close()


async def test_a_view_that_breaks_is_said(chromium: Browser, job: Employment) -> None:
    page = await open_signed_in(chromium, job.app, "/")
    await page.route("**/live/view", lambda route: route.fulfill(status=503))
    await page.goto(f"{job.app.url}{job.screen}")

    await expect(page.get_by_text("The page cannot be shown")).to_be_visible()
    await page.close()


async def test_the_screen_fits_every_width_also_with_text_twice_as_large(
    chromium: Browser, job: Employment
) -> None:
    settings = job.tools.settings.model_copy(update={"live_view_absence_seconds": 1.0})
    page = await open_signed_in(chromium, job.app, job.screen)
    async with replace(job, tools=replace(job.tools, settings=settings)).working():
        await sees_the_page(page)
        for text_size in ("100%", "200%"):
            for width in (320, 768, 1440):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.evaluate(
                    "size => document.documentElement.style.fontSize = size", text_size
                )
                assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
                assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
        await page.close()
