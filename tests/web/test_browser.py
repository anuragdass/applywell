import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

import pytest
from playwright.async_api import (
    APIResponse,
    BrowserContext,
    ConsoleMessage,
    Locator,
    Page,
    Request,
    Route,
    async_playwright,
    expect,
)
from sqlalchemy import exc, func, select

from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.events import send_heartbeat
from applywell.db.models import AccountRecord, AccountSessionRecord
from applywell.schemas.accounts import Credentials, SignedIn
from applywell.schemas.agent import AgentState, WorkerStatus
from applywell.web.design_tokens import READABLE_TEXT, VISIBLE_EDGE
from applywell.web.routes import overview
from applywell.web.templating import environment
from tests.conftest import eventually, expire_sessions
from tests.tcp_link import TcpLink
from tests.web.conftest import (
    EMAIL,
    PASSWORD,
    RECORD_PRESSES_SENT,
    RunningApp,
    after_the_quiet_moment,
    running_app,
    sent_from,
    stop_the_clock,
    the_answer_has_arrived,
)
from tests.web.test_live_updates import run_out_the_sessions
from tests.web.test_overview import beat

CONNECTIONS_PER_HOST = 6
RECORD_A_SWAP = (
    """document.addEventListener("htmx:afterSettle", () => { window.swapped = true; });"""
)
SET_HIDDEN = """hidden => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}"""


async def open_dashboard(context: BrowserContext, app: RunningApp) -> Page:
    await app.complete_setup()
    page = await context.new_page()
    await page.goto(f"{app.url}/")
    if page.url.endswith("/login"):
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_url(f"{app.url}/")
    return page


async def fill_access_form(page: Page, password: str = PASSWORD) -> None:
    await page.get_by_label("Email address").fill(EMAIL)
    await page.get_by_label("Password", exact=True).fill(password)


def password_field(page: Page) -> Locator:
    return page.get_by_label("Password", exact=True)


async def fill_basics(page: Page) -> None:
    await page.get_by_label("Full name").fill("Asha Testwell")
    await page.get_by_label("Country you live in").select_option("IN")
    # The page's script fills this in, and may not have loaded yet.
    await expect(page.get_by_label("Country code")).to_have_value("IN")
    await page.get_by_label("City you live in").fill("Pune")
    await page.get_by_label("Phone number").fill("98765 43210")
    await page.get_by_label("India", exact=True).check()


async def settled(page: Page) -> None:
    async def swapped() -> bool:
        return bool(await page.evaluate("window.swapped === true"))

    await eventually(swapped)
    await page.evaluate("window.swapped = false")


async def set_hidden(page: Page, hidden: bool) -> None:
    await page.evaluate(SET_HIDDEN, hidden)


async def open_streams(app: RunningApp, count: int) -> None:
    async def reached() -> bool:
        return app.context.broker.subscriber_count == count

    await eventually(reached, 10)


async def pause(app: RunningApp) -> None:
    account_id = await app.create_account()
    async with app.context.database.unit_of_work() as session:
        await set_paused(session, account_id, True)


async def test_more_tabs_than_the_browser_has_connections_stay_usable(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    pages: list[Page] = []
    for _ in range(CONNECTIONS_PER_HOST + 2):
        for earlier in pages[-1:]:
            await set_hidden(earlier, True)
        pages.append(await open_dashboard(browser, quiet_app))
    await open_streams(quiet_app, 1)

    await pages[-1].get_by_role("button", name="Pause").click()

    await expect(pages[-1].get_by_text("Paused", exact=True)).to_be_visible()
    await set_hidden(pages[0], False)
    await expect(pages[0].get_by_text("Paused", exact=True)).to_be_visible()


async def test_a_tab_hidden_during_a_change_shows_it_when_shown_again(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    await set_hidden(page, True)
    await open_streams(quiet_app, 0)

    await pause(quiet_app)
    await set_hidden(page, False)

    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()
    await open_streams(quiet_app, 1)


async def test_a_page_kept_for_back_and_forward_releases_and_reopens_its_stream(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)

    await page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))"
    )
    await open_streams(quiet_app, 0)
    await pause(quiet_app)
    await page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"
    )

    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()
    await open_streams(quiet_app, 1)


async def test_a_hidden_tab_does_not_retry_a_refused_stream(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)

    async def refuse(route: Route) -> None:
        await route.fulfill(status=503)

    await page.route("**/events", refuse)
    await set_hidden(page, True)
    await set_hidden(page, False)
    await expect(page.get_by_text("Lost contact with")).to_be_visible()
    await set_hidden(page, True)
    await page.unroute("**/events")
    await page.wait_for_timeout(2_000)
    assert quiet_app.context.broker.subscriber_count == 0

    await set_hidden(page, False)

    await open_streams(quiet_app, 1)
    await expect(page.get_by_text("Lost contact with")).to_be_hidden()
    await pause(quiet_app)
    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()


async def test_only_the_submitted_form_shows_that_it_is_busy(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def holding() -> bool:
        return bool(held)

    await page.route("**/agent/**", hold)
    await pause(quiet_app)
    await eventually(holding)
    await expect(page.locator("#agent-status.htmx-request")).to_be_visible()
    await expect(page.locator("#agent-status .button__busy")).to_be_hidden()
    await held.pop().continue_()

    await expect(page.get_by_role("button", name="Resume")).to_be_visible()
    await after_the_quiet_moment(page)
    await page.get_by_role("button", name="Resume").click()
    await eventually(holding)

    await expect(page.locator("#agent-status .button__busy")).to_be_visible()
    await held.pop().continue_()


async def test_pressing_pause_twice_asks_once_and_says_so(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def holding() -> bool:
        return bool(held)

    await page.route("**/agent/pause", hold)
    button = page.locator("#agent-toggle")
    width = await button.evaluate("item => item.offsetWidth")
    await button.press("Enter")
    await eventually(holding)

    await expect(button).to_have_accessible_name("Pausing")
    await expect(button).to_have_attribute("aria-disabled", "true")
    await expect(button).to_be_focused()
    await expect(page.get_by_role("status")).to_have_text("Pausing")
    assert await button.evaluate("item => item.offsetWidth") == width
    await button.press("Enter")
    await button.click(force=True)
    await page.wait_for_timeout(200)
    assert len(held) == 1

    await held.pop().continue_()
    await expect(button).to_have_accessible_name("Resume")
    await expect(button).to_be_focused()
    assert held == []


async def test_a_live_refresh_during_a_request_keeps_the_button_busy(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def holding() -> bool:
        return bool(held)

    await page.route("**/agent/pause", hold)
    button = page.locator("#agent-toggle")
    await button.click()
    await eventually(holding)
    quiet_app.context.broker.publish_to_everyone("refresh")
    await settled(page)

    await expect(button).to_have_accessible_name("Pausing")
    await expect(button).to_have_attribute("aria-disabled", "true")
    await button.click(force=True)
    await page.evaluate("document.querySelector('#agent-status form').requestSubmit()")
    await page.wait_for_timeout(200)
    assert len(held) == 1

    await held.pop().abort()
    await expect(button).to_have_accessible_name("Pause")
    await expect(button).not_to_have_attribute("aria-disabled", "true")


@pytest.mark.parametrize("first_drawn_by", ["the answer", "a live refresh"])
async def test_a_double_press_on_pause_pauses_and_a_later_press_resumes(
    browser: BrowserContext, quiet_app: RunningApp, first_drawn_by: str
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    await browser.add_init_script(RECORD_PRESSES_SENT)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    await stop_the_clock(page)
    held: list[tuple[Route, APIResponse]] = []

    async def hold_the_answer(route: Route) -> None:
        held.append((route, await route.fetch()))

    async def holding() -> bool:
        return bool(held)

    async def never_answer(route: Route) -> None:
        pass

    await page.route("**/agent/pause", hold_the_answer)
    if first_drawn_by == "the answer":
        await page.route("**/agent/status", never_answer)
    button = page.locator("#agent-toggle")

    await button.press("Enter")
    await eventually(holding)
    if first_drawn_by == "a live refresh":
        await expect(page.locator("#agent-resume-form")).to_be_attached()
        await page.route("**/agent/status", never_answer)
    else:
        await expect(button).to_have_accessible_name("Pausing")
    await button.press("Enter")
    assert await sent_from(page) == ["/agent/pause"]

    route, response = held.pop()
    await route.fulfill(response=response)
    await the_answer_has_arrived(page)
    await button.press("Enter")
    await page.clock.run_for(600)
    await expect(button).to_have_accessible_name("Resume")
    await button.press("Enter")
    assert await sent_from(page) == ["/agent/pause"]
    await expect(button).to_be_focused()

    await page.clock.run_for(100)
    await button.press("Enter")
    assert await sent_from(page) == ["/agent/pause", "/agent/resume"]
    await the_answer_has_arrived(page)
    await page.clock.run_for(100)
    await expect(button).to_have_accessible_name("Pause")


NOTE_PAUSED = """() => {
  window.sawPaused = false;
  const area = document.getElementById("agent-status");
  new MutationObserver(() => {
    window.sawPaused ||= area.querySelector(".status__label").textContent.trim() === "Paused";
  }).observe(area, { childList: true, subtree: true });
}"""


@pytest.mark.parametrize("refresh", ["answers", "is held", "fails"])
async def test_a_late_answer_to_pause_never_shows_that_the_resumed_agent_is_paused(
    browser: BrowserContext, quiet_app: RunningApp, refresh: str
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    await browser.add_init_script(RECORD_PRESSES_SENT)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    held: list[tuple[Route, APIResponse]] = []

    async def hold_the_answer(route: Route) -> None:
        held.append((route, await route.fetch()))

    async def holding() -> bool:
        return bool(held)

    async def never_answer(route: Route) -> None:
        pass

    await page.route("**/agent/pause", hold_the_answer)
    button = page.locator("#agent-toggle")
    await button.press("Enter")
    await eventually(holding)
    await expect(button).to_have_accessible_name("Resume")
    await after_the_quiet_moment(page)
    await button.press("Enter")
    await the_answer_has_arrived(page)
    await expect(page.get_by_role("heading", name="Checking")).to_be_visible()

    if refresh == "is held":
        await page.route("**/agent/status", never_answer)
    if refresh == "fails":
        await page.route("**/agent/status", lambda route: route.abort())
    await page.evaluate(NOTE_PAUSED)
    route, response = held.pop()
    await route.fulfill(response=response)
    await the_answer_has_arrived(page)

    await expect(page.get_by_role("heading", name="Checking")).to_be_visible()
    await expect(button).to_have_accessible_name("Pause")
    assert not await page.evaluate("window.sawPaused")


async def test_a_refresh_older_than_the_answer_to_pause_is_not_drawn_over_it(
    browser: BrowserContext, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    await browser.add_init_script(RECORD_PRESSES_SENT)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    monkeypatch.setattr(quiet_app.context.broker, "publish", lambda *_: None)
    held: list[tuple[Route, APIResponse]] = []

    async def hold_the_first(route: Route) -> None:
        if held:
            await route.continue_()
        else:
            held.append((route, await route.fetch()))

    async def holding() -> bool:
        return bool(held)

    await page.route("**/agent/status", hold_the_first)
    quiet_app.context.broker.publish_to_everyone("refresh")
    await eventually(holding)
    button = page.locator("#agent-toggle")
    await button.press("Enter")
    await the_answer_has_arrived(page)
    await expect(button).to_have_accessible_name("Resume")

    route, response = held[0]
    await route.fulfill(response=response)
    await page.wait_for_timeout(500)

    await expect(page.get_by_role("heading", name="Paused")).to_be_visible()
    await expect(button).to_have_accessible_name("Resume")


async def test_a_failure_that_pause_answers_with_is_not_cleared_by_a_redraw(
    browser: BrowserContext, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: object) -> AgentState:
        raise RuntimeError("broken")

    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    monkeypatch.setattr(overview, "set_paused", broken)

    await page.locator("#agent-toggle").click()

    await expect(page.get_by_role("alert")).to_contain_text("Something went wrong")
    await page.wait_for_timeout(500)
    await expect(page.get_by_role("alert")).to_contain_text("Something went wrong")


async def test_a_button_can_be_pressed_again_after_its_request_failed(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await page.route("**/agent/pause", lambda route: route.abort())
    button = page.locator("#agent-toggle")

    await button.click()

    await expect(button).to_have_accessible_name("Pause")
    await expect(button).not_to_have_attribute("aria-disabled", "true")
    await expect(page.get_by_role("alert")).to_contain_text("may still have happened")


async def test_a_request_without_an_answer_ends_in_words_and_a_working_button(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await browser.add_init_script(RECORD_A_SWAP)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    await open_streams(quiet_app, 1)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route("**/agent/pause", hold)
    await page.evaluate("htmx.config.timeout = 500")
    button = page.locator("#agent-toggle")
    await button.press("Enter")
    await expect(button).to_have_accessible_name("Pausing")

    await expect(page.get_by_role("alert")).to_contain_text("may still have happened")
    await expect(button).to_have_accessible_name("Pause")
    await expect(button).to_be_focused()
    await page.wait_for_timeout(1_000)
    assert quiet_app.context.broker.subscriber_count == 1
    await expect(page.get_by_text("Lost contact with")).to_be_hidden()

    await page.unroute("**/agent/pause")
    await button.press("Enter")
    await expect(button).to_have_accessible_name("Resume")
    await expect(page.locator("#notices")).to_be_empty()


async def test_a_form_is_free_again_when_the_page_it_leads_to_does_not_open(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    await page.clock.install()
    await page.route("**/login", lambda route: route.fulfill(status=204))
    await browser.clear_cookies()
    button = page.locator("#agent-toggle")
    async with page.expect_request("**/login"):
        await button.click()

    await page.clock.fast_forward(29_000)
    await expect(button).to_have_accessible_name("Pausing")
    await page.clock.fast_forward(1_000)

    await expect(page.locator("#notices .notice")).to_contain_text("Reload this page to go on.")
    await expect(button).to_have_accessible_name("Pause")
    await expect(button).not_to_have_attribute("aria-disabled", "true")
    async with page.expect_request("**/login"):
        await button.click()
    await expect(button).to_have_accessible_name("Pausing")
    await expect(page.locator("#notices")).to_be_empty()
    await page.unroute("**/login")
    await page.reload()
    await expect(page).to_have_url(f"{quiet_app.url}/login")


COUNT_NOTICES = """() => {
  window.noticesShown = 0;
  new MutationObserver((changes) => {
    window.noticesShown += changes.filter((change) => change.addedNodes.length).length;
  }).observe(document.getElementById("notices"), { childList: true });
}"""


STATUS_AT_REST = """() =>
  performance.getEntriesByType("resource").some(({ name }) => name.endsWith("/agent/status"))
  && !document.querySelector(".htmx-request, .htmx-swapping, .htmx-settling")"""


@pytest.mark.parametrize("ending", ["timeout", "failed connection"])
@pytest.mark.parametrize("replaced", [True, False])
async def test_a_missing_answer_is_reported_once_also_when_the_form_was_replaced(
    browser: BrowserContext, quiet_app: RunningApp, ending: str, replaced: bool
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    await page.wait_for_function(STATUS_AT_REST)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route("**/agent/pause", hold)
    await page.evaluate(COUNT_NOTICES)
    if ending == "timeout":
        await page.evaluate("htmx.config.timeout = 3000")
    sender = await page.query_selector("#agent-pause-form")
    assert sender
    button = page.locator("#agent-toggle")
    await button.click()
    await expect(button).to_have_accessible_name("Pausing")

    if replaced:
        async with quiet_app.signed_in_client() as (other_tab, token):
            await other_tab.post("/agent/pause", data={"csrf_token": token})
            await expect(button).to_have_accessible_name("Resume")
            await other_tab.post("/agent/resume", data={"csrf_token": token})
            await expect(button).to_have_accessible_name("Pausing")
    assert await sender.evaluate("(form) => form.isConnected") is not replaced
    if ending == "failed connection":
        await held[0].abort()

    await expect(page.locator("#notices .notice")).to_contain_text("may still have happened")
    await expect(button).to_have_accessible_name("Pause")
    await expect(button).not_to_have_attribute("aria-disabled", "true")
    await page.wait_for_timeout(300)
    assert await page.evaluate("window.noticesShown") == 1


FORMS = environment.from_string("""
{% import "macros/ui.html" as ui %}
{% for name in forms %}
<form id="{{ name }}" method="post" action="/apply"{% if live %} hx-post="/apply"{% endif %}>
  <label>Note for {{ name }} <input name="note"></label>
  {% if apply == "unavailable" %}
  {{ ui.button("Apply", disabled_reason="Add a resume first.", id="apply-" ~ name) }}
  {% elif apply == "available" %}
  {{ ui.button("Apply", busy_label="Applying") }}
  {% endif %}
  {% if skip %}{{ ui.button("Skip", variant="secondary", busy_label="Skipping") }}{% endif %}
</form>
{% endfor %}
""")


@dataclass
class FormPage:
    page: Page
    app: RunningApp
    held: list[Route] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    markup: str = ""
    shows: int = 0

    async def show(
        self,
        forms: Sequence[str] = ("first",),
        apply: Literal["available", "unavailable", "absent"] = "available",
        skip: bool = False,
        live: bool = True,
    ) -> None:
        self.markup = FORMS.render(forms=forms, apply=apply, skip=skip, live=live)
        self.shows += 1
        self.markup += f'<span id="shown-{self.shows}">Shown</span>'
        self.app.context.broker.publish_to_everyone("refresh")
        await expect(self.page.locator(f"#shown-{self.shows}")).to_be_visible()
        await expect(self.page.locator(".htmx-settling")).to_have_count(0)
        await after_the_quiet_moment(self.page)

    async def state(self) -> dict[str, list[str]]:
        states: dict[str, list[str]] = await self.page.evaluate(
            """() => Object.fromEntries([...document.querySelectorAll("#agent-status form")].map(
              (form) => [form.id, [...form.querySelectorAll(".button")].map((button) => {
                if (button.classList.contains("button--busy")) return "busy";
                return button.ariaDisabled ? "off" : "on";
              })],
            ))"""
        )
        return states

    async def sent(self, count: int) -> None:
        async def reached() -> bool:
            return len(self.held) == count

        await eventually(reached)
        await asyncio.sleep(0.2)
        assert len(self.held) == count


@pytest.fixture
async def form_page(browser: BrowserContext, quiet_app: RunningApp) -> FormPage:
    await browser.add_init_script(RECORD_A_SWAP)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    shown = FormPage(page, quiet_app)

    async def answer(route: Route) -> None:
        await route.fulfill(content_type="text/html", body=shown.markup)

    async def hold(route: Route) -> None:
        shown.held.append(route)

    page.on("pageerror", lambda error: shown.errors.append(str(error)))
    await page.route("**/agent/status", answer)
    await page.route("**/apply", hold)
    return shown


RECORD_IDLE_BUTTONS = """() => window.addEventListener("htmx:afterSwap", () => {
  window.idle = [...document.querySelectorAll("#agent-status .button:not([aria-disabled])")]
    .map((button) => button.form.id);
}, { once: true })"""


async def test_forms_with_the_same_address_do_not_answer_for_each_other(
    form_page: FormPage,
) -> None:
    page = form_page.page
    await form_page.show(forms=("first", "second"))

    await page.locator("#first .button").click()
    await form_page.sent(1)
    assert await form_page.state() == {"first": ["busy"], "second": ["on"]}

    await page.evaluate(RECORD_IDLE_BUTTONS)
    await form_page.show(forms=("second", "first"))
    assert await page.evaluate("window.idle") == ["second"]
    assert await form_page.state() == {"second": ["on"], "first": ["busy"]}

    await page.locator("#second .button").click()
    await form_page.sent(2)
    assert await form_page.state() == {"second": ["busy"], "first": ["busy"]}

    await form_page.held[0].abort()
    await expect(page.locator("#first .button")).not_to_have_attribute("aria-disabled", "true")
    assert await form_page.state() == {"second": ["busy"], "first": ["on"]}
    assert form_page.errors == []


async def test_a_form_replaced_while_busy_shows_the_button_that_was_pressed(
    form_page: FormPage,
) -> None:
    await form_page.show(skip=True)
    await form_page.page.get_by_role("button", name="Skip").click()
    await form_page.sent(1)
    assert await form_page.state() == {"first": ["off", "busy"]}

    await form_page.show(skip=True)
    assert await form_page.state() == {"first": ["off", "busy"]}

    await form_page.show(skip=True, apply="unavailable")
    assert await form_page.state() == {"first": ["off", "busy"]}

    await form_page.show(apply="unavailable")
    assert await form_page.state() == {"first": ["off"]}

    await form_page.held[0].abort()
    await form_page.show(skip=True)
    assert await form_page.state() == {"first": ["on", "on"]}
    assert form_page.errors == []


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("skip", [True, False])
async def test_enter_does_not_send_an_unavailable_action(
    form_page: FormPage, live: bool, skip: bool
) -> None:
    await form_page.show(apply="unavailable", skip=skip, live=live)
    page = form_page.page

    await page.get_by_label("Note for first").press("Enter")
    await page.evaluate("document.getElementById('first').requestSubmit()")
    await page.locator("#apply-first").press("Enter")
    await form_page.sent(0)

    assert await form_page.state() == {"first": ["off", "on"] if skip else ["off"]}
    if skip:
        await page.get_by_role("button", name="Skip").click(no_wait_after=True)
        await form_page.sent(1)
    assert form_page.errors == []


@pytest.mark.parametrize("skip", [True, False])
async def test_enter_does_not_send_an_unavailable_action_without_javascript(
    quiet_app: RunningApp, skip: bool
) -> None:
    sent: list[str] = []
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=False)
        page.on("request", lambda request: sent.append(request.method))
        await page.goto(f"{quiet_app.url}/gallery")
        await page.set_content(
            FORMS.render(forms=["first"], apply="unavailable", skip=skip, live=False)
        )
        sent.clear()

        await page.get_by_label("Note for first").press("Enter")
        await page.wait_for_timeout(300)

        await chromium.close()
    assert sent == []


@pytest.mark.parametrize("live", [True, False])
async def test_a_form_without_a_button_is_sent_once_at_a_time(
    form_page: FormPage, live: bool
) -> None:
    await form_page.show(apply="absent", live=live)
    note = form_page.page.get_by_label("Note for first")
    keyboard = form_page.page.keyboard

    await note.focus()
    await keyboard.press("Enter")
    await form_page.sent(1)
    await keyboard.press("Enter")
    await form_page.sent(1)

    if live:
        await form_page.held[0].abort()
        await expect(form_page.page.get_by_role("alert")).to_contain_text("did not answer")
        await note.press("Enter")
        await form_page.sent(2)
    assert form_page.errors == []


async def test_the_end_of_loading_does_not_free_a_button_already_pressed(
    form_page: FormPage,
) -> None:
    await form_page.show()
    await form_page.page.get_by_role("button", name="Apply").click()
    await form_page.sent(1)

    await form_page.page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: false }))"
    )

    assert await form_page.state() == {"first": ["busy"]}


async def test_the_email_field_has_focus_first_and_the_password_after_a_wrong_one(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/login")
    await expect(page.get_by_label("Email address")).to_be_focused()

    await page.keyboard.type(EMAIL)
    await page.keyboard.press("Tab")
    await page.keyboard.type("not-the-password")
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("That email address or password is not right")).to_be_visible()
    await expect(password_field(page)).to_be_focused()
    await expect(password_field(page)).to_have_attribute("aria-invalid", "true")
    await expect(page.get_by_label("Email address")).to_have_value(EMAIL)


async def test_a_person_signs_up_signs_out_and_signs_in_again_without_errors(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    errors: list[str] = []

    def record(message: ConsoleMessage) -> None:
        if message.type == "error":
            errors.append(message.text)

    page.on("console", record)
    page.on("pageerror", lambda error: errors.append(str(error)))
    await page.goto(f"{quiet_app.url}/")
    await expect(page).to_have_url(f"{quiet_app.url}/signup")

    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").press("Enter")
    await expect(page.get_by_role("heading", name="About you")).to_be_visible()
    await fill_basics(page)
    await page.get_by_role("button", name="Save and continue").press("Enter")
    await page.get_by_role("button", name="Skip for now").press("Enter")
    await expect(page.get_by_role("heading", name="Work permission")).to_be_visible()
    await page.get_by_role("button", name="Skip for now").press("Enter")
    await expect(page.get_by_role("heading", name="Jobs you want")).to_be_visible()
    await page.get_by_role("button", name="Skip for now").press("Enter")
    await expect(page).to_have_url(f"{quiet_app.url}/")
    for _ in range(3):
        await open_streams(quiet_app, 1)
        await page.get_by_role("button", name="Sign out").click()
        await expect(page).to_have_url(f"{quiet_app.url}/login")
        await open_streams(quiet_app, 0)
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{quiet_app.url}/")

    assert errors == []


async def test_a_second_person_joins_and_each_keeps_their_own_agent(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/")
    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("link", name="Home").click()
    await page.get_by_role("button", name="Pause").click()
    await expect(page.get_by_role("button", name="Resume")).to_be_visible()
    await page.get_by_role("button", name="Sign out").click()

    await page.get_by_role("link", name="Create an account").press("Enter")
    await page.get_by_label("Email address").fill("second@example.com")
    await password_field(page).fill(PASSWORD)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("link", name="Home").click()

    await expect(page.get_by_role("button", name="Pause")).to_be_visible()
    await page.get_by_role("button", name="Sign out").click()
    await fill_access_form(page)
    await page.get_by_role("button", name="Sign in").click()
    await page.get_by_role("link", name="Home").click()
    await expect(page.get_by_role("button", name="Resume")).to_be_visible()


async def test_signing_out_in_one_tab_takes_the_others_to_sign_in(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    first = await open_dashboard(browser, quiet_app)
    second = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 2)

    await first.get_by_role("button", name="Sign out").click()

    await expect(second).to_have_url(f"{quiet_app.url}/login")


async def test_the_password_can_be_shown_while_it_is_chosen(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/signup")
    field = password_field(page)
    await field.fill(PASSWORD)
    await expect(field).to_have_attribute("type", "password")

    await page.get_by_role("button", name="Show password").press("Space")
    await expect(field).to_have_attribute("type", "text")
    await expect(page.locator("#announcer")).to_have_text("The password is shown.")
    hide = page.get_by_role("button", name="Hide password")
    await expect(hide).to_be_focused()
    await hide.press("Enter")

    await expect(field).to_have_attribute("type", "password")
    await expect(page).to_have_url(f"{quiet_app.url}/signup")


async def test_without_javascript_there_is_no_show_password_control_and_sign_up_works(
    quiet_app: RunningApp,
) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=False)
        await page.goto(f"{quiet_app.url}/signup")
        await expect(page.locator("[data-reveal]")).to_be_hidden()

        await fill_access_form(page)
        await page.get_by_role("button", name="Create account").click()

        await expect(page.get_by_role("heading", name="About you")).to_be_visible()
        await chromium.close()


async def click_twice(page: Page) -> None:
    box = await page.get_by_role("button", name="Create account").bounding_box()
    assert box
    middle = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    await page.mouse.click(*middle)
    await page.wait_for_timeout(100)
    await page.mouse.click(*middle)


async def press_enter_twice(page: Page) -> None:
    await page.keyboard.press("Enter")
    await page.wait_for_timeout(100)
    await page.keyboard.press("Enter")


# Playwright cannot read a page whose navigation is pending, so the page reports each press.
# Enter in a field presses the submit button too.
PRESS_REPORT = "press-report "
REPORT_PRESSES = f"""window.addEventListener("click", (event) => {{
  const button = event.target.closest("button[type=submit]");
  if (!button) return;
  setTimeout(() => {{
    const busy = button.querySelector(".button__busy");
    console.log("{PRESS_REPORT}" + JSON.stringify([
      event.defaultPrevented,
      getComputedStyle(busy).visibility,
      busy.textContent.trim(),
      button.ariaDisabled,
      document.getElementById("announcer").textContent,
    ]));
  }});
}}, true)"""
# A submit that leads nowhere, as when the person stops the page from loading.
STAY_ON_THE_PAGE = """window.addEventListener("submit", (event) => event.preventDefault())"""
BUSY_STATE = """() => [
  getComputedStyle(document.querySelector(".button__busy")).visibility,
  document.querySelector("form button[type=submit]").ariaDisabled,
]"""


async def reported_presses(page: Page) -> list[str]:
    presses: list[str] = []

    def record(message: ConsoleMessage) -> None:
        # Chromium writes messages of its own here, such as one about autofocus when it is busy.
        if message.text.startswith(PRESS_REPORT):
            presses.append(message.text.removeprefix(PRESS_REPORT))

    page.on("console", record)
    await page.add_init_script(REPORT_PRESSES)
    return presses


@pytest.mark.parametrize("submit_twice", [click_twice, press_enter_twice])
async def test_submitting_sign_up_twice_still_signs_the_person_in(
    browser: BrowserContext,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    submit_twice: Callable[[Page], Awaitable[None]],
) -> None:
    register = quiet_app.context.accounts.register
    release = asyncio.Event()

    async def held(credentials: Credentials) -> SignedIn:
        signed_in = await register(credentials)
        await release.wait()
        return signed_in

    monkeypatch.setattr(quiet_app.context.accounts, "register", held)
    page = await browser.new_page()
    presses = await reported_presses(page)
    await page.goto(f"{quiet_app.url}/signup")
    await fill_access_form(page)

    async def both_reported() -> bool:
        return len(presses) == 2

    try:
        await submit_twice(page)
        await eventually(both_reported, 5)
    finally:
        release.set()

    busy = ["visible", "Creating account", "true", "Creating account"]
    assert [json.loads(press) for press in presses] == [[False, *busy], [True, *busy]]
    await expect(page.get_by_role("heading", name="About you")).to_be_visible()
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(AccountRecord.id))) == 1
        assert await session.scalar(select(func.count(AccountSessionRecord.id))) == 1


async def test_the_form_works_again_after_a_failed_connection_and_back(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await quiet_app.complete_setup()
    page = await browser.new_page()
    async with TcpLink("127.0.0.1", quiet_app.port) as link:
        url = f"http://127.0.0.1:{link.port}"
        await page.goto(f"{url}/login?expired=1")
        await fill_access_form(page)
        link.cut()
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_url("chrome-error://**")
        await link.restore()

        await page.go_back()
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()

        await expect(page).to_have_url(f"{url}/")


# Each submit that is not blocked is counted, and the page stays.
COUNT_SUBMITS = """window.submits = 0;
window.addEventListener("submit", (event) => {
  window.submits += 1;
  event.preventDefault();
});"""
ADD_A_SECOND_BUTTON = """() => {
  const first = document.querySelector("form button[type=submit]");
  const second = first.cloneNode(true);
  second.id = "second";
  first.after(second);
}"""


@pytest.mark.parametrize(
    "presses",
    [
        ["form.requestSubmit()", "form.requestSubmit()"],
        ["first.click()", "form.requestSubmit(first)"],
        ["second.click()", "first.click()"],
        ["second.click()", "form.requestSubmit()"],
    ],
)
async def test_a_busy_form_is_not_submitted_again(
    browser: BrowserContext, quiet_app: RunningApp, presses: list[str]
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.add_init_script(COUNT_SUBMITS)
    await page.goto(f"{quiet_app.url}/login")
    await fill_access_form(page)
    await page.evaluate(ADD_A_SECOND_BUTTON)

    states = await page.evaluate(
        f"""() => {{
          const [first, second] = document.querySelectorAll("form button[type=submit]");
          const form = first.form;
          {"; ".join(presses)};
          return [first, second].map((button) => [
            button.classList.contains("button--busy"), button.ariaDisabled,
          ]);
        }}"""
    )

    pressed_second = presses[0].startswith("second")
    assert await page.evaluate("window.submits") == 1
    assert states == [[not pressed_second, "true"], [pressed_second, "true"]]


async def test_signing_out_twice_asks_once_and_says_so(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await page.evaluate(COUNT_SUBMITS)
    button = page.locator(".sidebar__account button")

    await button.press("Enter")
    await button.press("Enter")

    await expect(button).to_have_accessible_name("Signing out")
    await expect(page.get_by_role("status")).to_have_text("Signing out")
    assert await page.evaluate("window.submits") == 1


async def test_a_button_sent_as_busy_stays_busy(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    async def send_busy(route: Route) -> None:
        response = await route.fetch()
        page = (await response.text()).replace(
            'class="button button--primary"',
            'class="button button--primary button--busy" aria-disabled="true"',
        )
        await route.fulfill(response=response, body=page)

    await quiet_app.create_account()
    page = await browser.new_page()
    await page.route("**/login", send_busy)
    await page.add_init_script(COUNT_SUBMITS)
    await page.goto(f"{quiet_app.url}/login")
    await fill_access_form(page)
    await page.evaluate("document.querySelector('form').requestSubmit()")

    assert await page.evaluate(BUSY_STATE) == ["visible", "true"]
    assert await page.evaluate("window.submits") == 0


@pytest.mark.parametrize("freed_by", ["pageshow", "time"])
async def test_a_busy_form_is_freed(
    browser: BrowserContext, quiet_app: RunningApp, freed_by: str
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.clock.install()
    await page.add_init_script(STAY_ON_THE_PAGE)
    await page.goto(f"{quiet_app.url}/login")
    await fill_access_form(page)
    await page.get_by_role("button", name="Sign in").click()
    assert await page.evaluate(BUSY_STATE) == ["visible", "true"]

    if freed_by == "time":
        await page.clock.fast_forward(30_000)
    else:
        await page.evaluate(
            "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"
        )

    assert await page.evaluate(BUSY_STATE) == ["hidden", None]


@pytest.mark.parametrize("hidden", [False, True])
async def test_an_open_page_says_that_its_session_ended(
    browser: BrowserContext,
    quiet_app: RunningApp,
    monkeypatch: pytest.MonkeyPatch,
    hidden: bool,
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)

    if hidden:
        await set_hidden(page, True)
        await open_streams(quiet_app, 0)
        await expire_sessions(quiet_app.context.database)
        await set_hidden(page, False)
    else:
        await run_out_the_sessions(quiet_app, monkeypatch)

    await expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()


async def test_the_restart_command_can_be_copied_with_the_keyboard(
    browser: BrowserContext, app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(heartbeat_timeout_seconds=0.5)) as app:

        async def offline() -> bool:
            return app.context.presence.status is WorkerStatus.OFFLINE

        await eventually(offline)
        await browser.grant_permissions(["clipboard-read", "clipboard-write"], origin=app.url)
        await browser.add_init_script(RECORD_A_SWAP)
        page = await open_dashboard(browser, app)

        # Opening the stream replaces the status once, and the button with it.
        await settled(page)
        await page.clock.install()
        copy = page.get_by_role("button", name="Copy command")
        done = page.get_by_role("button", name="Copied")

        await copy.press("Enter")

        await expect(done).to_be_visible()
        await expect(page.get_by_role("status")).to_have_text("Copied")
        copied = await page.evaluate("navigator.clipboard.readText()")

        app.context.broker.publish_to_everyone("refresh")
        await settled(page)
        await expect(done).to_be_visible()
        await expect(done).to_be_focused()

        await page.clock.fast_forward(4_000)
        await expect(copy).to_be_visible()
        await expect(copy).to_be_focused()

    assert copied == "docker compose restart redis worker beat"


async def test_a_command_that_cannot_be_copied_says_what_to_do(
    browser: BrowserContext, app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(heartbeat_timeout_seconds=0.5)) as app:
        await browser.add_init_script(
            "navigator.clipboard.writeText = () => Promise.reject(new Error('refused'))"
        )
        page = await open_dashboard(browser, app)

        await page.get_by_role("button", name="Copy command").click()

        hint = "Select it above and copy it yourself."
        await expect(page.locator(".command__hint")).to_contain_text(hint)
        await expect(page.locator(".command__hint")).to_be_visible()
        await expect(page.get_by_role("status")).to_contain_text(hint)
        await expect(page.get_by_role("button", name="Copy command")).to_be_visible()


async def test_without_javascript_pausing_works_and_nothing_offers_to_copy(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with (
        running_app(app_settings(heartbeat_timeout_seconds=600)) as app,
        async_playwright() as playwright,
    ):
        await beat(app, database)
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(java_script_enabled=False)
        page = await open_dashboard(context, app)
        await page.get_by_role("button", name="Pause").click()
        await expect(page.get_by_role("button", name="Resume")).to_be_visible()

        app.context.presence.status = WorkerStatus.OFFLINE
        await page.reload()

        await expect(page.get_by_text("docker compose restart")).to_be_visible()
        await expect(page.get_by_role("button", name="Copy command")).to_be_hidden()
        await chromium.close()


@pytest.mark.parametrize("web_restarts", [False, True])
async def test_the_status_recovers_from_a_database_outage_without_asking_again(
    browser: BrowserContext,
    app_settings: Callable[..., Settings],
    settings: Settings,
    database: Database,
    web_restarts: bool,
) -> None:
    status_requests: list[Request] = []

    def record(request: Request) -> None:
        if request.url.endswith("/agent/status"):
            status_requests.append(request)

    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        proxied = app_settings(
            postgres_host="127.0.0.1",
            postgres_port=link.port,
            heartbeat_timeout_seconds=600,
            listener_backoff_max_seconds=1,
        )
        async with running_app(proxied) as app:
            page = await open_dashboard(browser, app)
            await open_streams(app, 1)
            async with database.unit_of_work() as session:
                await send_heartbeat(session)
            await expect(page.get_by_text("Running", exact=True)).to_be_visible()
            page.on("request", record)
            if web_restarts:
                await app.stop()
                link.cut()
            else:
                link.cut()
                await expect(page.get_by_text("Cannot reach the database")).to_be_visible()
                await assert_nothing_is_asked_again(page, status_requests)
                await link.restore()
                await expect(page.get_by_text("Checking", exact=True)).to_be_visible()

        if web_restarts:
            async with running_app(proxied, wait_for_listener=False, port=app.port):
                await expect(page.get_by_text("Cannot reach the database")).to_be_visible()
                await assert_nothing_is_asked_again(page, status_requests)
                await link.restore()
                await expect(page.get_by_text("Checking", exact=True)).to_be_visible()


async def assert_nothing_is_asked_again(page: Page, requests: list[Request]) -> None:
    await page.wait_for_timeout(1_000)
    settled = len(requests)
    await page.wait_for_timeout(7_000)
    assert len(requests) == settled


async def test_try_again_fetches_the_status_when_no_event_will_follow(
    browser: BrowserContext, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exhausted(*_: object) -> AgentState:
        raise exc.TimeoutError("QueuePool limit reached")

    await browser.add_init_script(RECORD_A_SWAP)
    page = await open_dashboard(browser, quiet_app)
    await settled(page)
    with monkeypatch.context() as patched:
        patched.setattr(overview, "get_agent_state", exhausted)
        quiet_app.context.broker.publish_to_everyone("refresh")
        retry = page.get_by_role("button", name="Try again")
        await expect(retry).to_be_visible()
        await settled(page)
    await after_the_quiet_moment(page)

    await retry.press("Enter")

    heading = page.get_by_role("heading", name="Checking")
    await expect(heading).to_be_visible()
    await expect(retry).to_be_hidden()
    await expect(heading).to_be_focused()


@pytest.mark.parametrize("focused", [".sidebar__account button", "body"])
async def test_a_replaced_status_leaves_focus_that_was_elsewhere_alone(
    browser: BrowserContext, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch, focused: str
) -> None:
    async def exhausted(*_: object) -> AgentState:
        raise exc.TimeoutError("QueuePool limit reached")

    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    with monkeypatch.context() as patched:
        patched.setattr(overview, "get_agent_state", exhausted)
        quiet_app.context.broker.publish_to_everyone("refresh")
        await expect(page.get_by_role("button", name="Try again")).to_be_visible()
    await page.locator(focused).focus()

    quiet_app.context.broker.publish_to_everyone("refresh")

    await expect(page.get_by_role("heading", name="Checking")).to_be_visible()
    assert await page.locator(focused).evaluate("item => item === document.activeElement")


@pytest.mark.parametrize("width", [320, 768, 1440])
async def test_pages_fit_their_screen_and_use_the_product_font(
    browser: BrowserContext, quiet_app: RunningApp, width: int
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await page.set_viewport_size({"width": width, "height": 800})
    problems: list[str] = []
    page.on("console", lambda message: problems.append(message.text))

    for path in ("/", "/gallery", "/nowhere"):
        await page.goto(f"{quiet_app.url}{path}")
        assert await page.evaluate(
            """async () => {
              await document.fonts.ready;
              return [
                document.documentElement.scrollWidth - innerWidth,
                [...document.fonts].some(
                  (font) => font.family.includes("Figtree") && font.status === "loaded"
                ),
              ];
            }"""
        ) == [0, True]

    missing_page = "Failed to load resource: the server responded with a status of 404 (Not Found)"
    assert problems == [missing_page]


# Large text keeps the rounding of glyph widths out of the measurement.
MEASURE_TEXT = """async () => {
  const lines = ["400", "650"].map((weight) => {
    const line = document.createElement("p");
    line.style.cssText = `position: absolute; white-space: nowrap; line-height: 2;
      letter-spacing: 0; font-size: 200px; font-weight: ${weight}`;
    const words = document.createElement("span");
    words.textContent = "Applying now to Halden Systems, step 3 of 6. Answer 2 questions";
    const baseline = document.createElement("span");
    baseline.style.cssText = "display: inline-block";
    line.append(words, baseline);
    document.body.append(line);
    return { line, words, baseline };
  });
  lines.forEach(({ line }) => line.offsetWidth);
  await document.fonts.ready;
  return lines.map(({ line, words, baseline }) => {
    const box = words.getBoundingClientRect();
    return [
      box.width,
      box.height,
      baseline.getBoundingClientRect().bottom - line.getBoundingClientRect().top,
    ];
  });
}"""


async def test_a_font_that_fails_to_load_leaves_text_the_same_size(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await quiet_app.create_account()
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/login")
    with_the_font = await page.evaluate(MEASURE_TEXT)

    await page.route("**/*.woff2", lambda route: route.abort())
    await page.reload()
    without_it = await page.evaluate(MEASURE_TEXT)

    for (width, height, baseline), fallback in zip(with_the_font, without_it, strict=True):
        assert fallback[0] != width
        assert fallback == [
            pytest.approx(width, rel=0.02),
            pytest.approx(height, abs=2),
            pytest.approx(baseline, abs=2),
        ]


async def test_addresses_and_figures_are_set_without_kerning(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")

    for selector in (".control__input", ".exact", ".gallery__value", ".specimen__token", ".ink"):
        await expect(page.locator(selector).first).to_have_css("font-kerning", "none")


MEASURE_CONTRAST = """
  const channels = (colour) => colour.match(/[\\d.]+/g).map(Number);
  const luminance = (colour) => {
    const [red, green, blue] = channels(colour).slice(0, 3).map((value) => {
      const channel = value / 255;
      return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
  };
  const ground = (element) => {
    const colour = getComputedStyle(element).backgroundColor;
    return channels(colour)[3] === 0 ? ground(element.parentElement) : colour;
  };
  const contrast = (first, second) => {
    const [dark, light] = [luminance(first), luminance(second)].sort((a, b) => a - b);
    return (light + 0.05) / (dark + 0.05);
  };
"""
TEXT_CONTRAST = f"""() => {{{MEASURE_CONTRAST}
  return [...document.querySelectorAll("#buttons :is(.button, .link, p, span)")].map((item) => [
    item.className + " " + item.textContent.trim(),
    contrast(ground(item), getComputedStyle(item).color),
  ]);
}}"""
RING_CONTRAST = f"""() => {{{MEASURE_CONTRAST}
  return [...document.querySelectorAll("[data-state=focus]")].map((item) => [
    item.className + " " + item.textContent.trim(),
    contrast(ground(item.parentElement), getComputedStyle(item).outlineColor),
  ]);
}}"""


async def test_every_button_and_link_is_readable_and_big_enough_to_touch(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.set_viewport_size({"width": 320, "height": 800})
    await page.goto(f"{quiet_app.url}/gallery")

    measured: list[tuple[str, float]] = await page.evaluate(TEXT_CONTRAST)
    sizes: list[tuple[float, float]] = await page.locator(
        "#buttons :is(.button, .link--standalone):visible"
    ).evaluate_all("items => items.map((item) => [item.offsetWidth, item.offsetHeight])")

    assert len(measured) > 200
    assert [item for item in measured if item[1] < READABLE_TEXT] == []
    assert [size for size in sizes if min(size) < 44] == []


async def test_every_focus_ring_stands_out_and_keeps_off_the_words_beside_it(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")

    rings: list[tuple[str, float]] = await page.evaluate(RING_CONTRAST)
    reach: list[float] = await page.locator("p > .link[data-state=focus]").evaluate_all(
        """links => links.map((link) => {
          const { outlineWidth, outlineOffset, marginRight } = getComputedStyle(link);
          return parseFloat(outlineWidth) + parseFloat(outlineOffset) - parseFloat(marginRight);
        })"""
    )

    assert len(rings) > 40
    assert [ring for ring in rings if ring[1] < VISIBLE_EDGE] == []
    assert reach == [1] * 4


async def test_an_icon_only_button_has_a_name(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/gallery")

    names = await page.get_by_role("button", name="Close", exact=True).count()
    busy_names = await page.get_by_role("button", name="Closing", exact=True).count()

    assert names + busy_names == await page.locator(".button--icon").count() > 0


@pytest.mark.parametrize("ground", ["page", "on-accent"])
async def test_an_unavailable_button_ignores_the_pointer(
    browser: BrowserContext, quiet_app: RunningApp, ground: str
) -> None:
    page = await browser.new_page()
    await page.emulate_media(reduced_motion="reduce")
    await page.goto(f"{quiet_app.url}/gallery")
    buttons = page.locator(f".theme--light .button-ground--{ground} .button[aria-disabled=true]")

    for button in await buttons.all():
        await button.scroll_into_view_if_needed()
        await page.mouse.move(0, 0)
        before = await button.evaluate(LOOK)
        await button.hover(force=True)
        assert await button.evaluate(LOOK) == before
        await page.mouse.down()
        assert (await button.evaluate(LOOK))[:2] == before[:2]
        await page.mouse.up()


async def test_forced_colours_still_tell_the_main_and_the_unavailable_button_apart(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.emulate_media(forced_colors="active")
    await page.goto(f"{quiet_app.url}/gallery")
    edge = """item => {
      const { borderTopWidth, borderTopColor } = getComputedStyle(item);
      return [borderTopWidth, borderTopColor];
    }"""
    row = page.locator(".button-row").first
    main = await row.locator(".button--primary").evaluate(edge)
    second = await row.locator(".button--secondary").evaluate(edge)
    unavailable = await page.locator("#light-page-secondary").evaluate(edge)

    assert (main[0], second[0]) == ("2px", "1px")
    assert unavailable[1] != second[1]


@pytest.mark.parametrize("path", ["/", "/login"])
async def test_a_short_page_does_not_scroll(
    browser: BrowserContext, quiet_app: RunningApp, path: str
) -> None:
    page = await open_dashboard(browser, quiet_app)
    if path == "/login":
        await browser.clear_cookies()
    await page.set_viewport_size({"width": 1440, "height": 720})
    await page.goto(f"{quiet_app.url}{path}")

    assert await page.evaluate("document.documentElement.scrollHeight") == 720


async def test_the_gallery_fits_a_phone_with_text_twice_as_large(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.set_viewport_size({"width": 320, "height": 800})
    await page.goto(f"{quiet_app.url}/gallery")
    await page.evaluate("document.styleSheets[0].insertRule('html { font-size: 200% }')")

    assert await page.evaluate("document.documentElement.scrollWidth") == 320


LOOK = """item => {
  const { backgroundColor, color, outlineStyle, outlineWidth, outlineColor } =
    getComputedStyle(item);
  return [backgroundColor, color, outlineStyle, outlineWidth, outlineColor];
}"""


@pytest.mark.parametrize("ground", ["page", "on-accent"])
async def test_the_gallery_shows_the_states_a_pointer_and_the_keyboard_cause(
    browser: BrowserContext, quiet_app: RunningApp, ground: str
) -> None:
    page = await browser.new_page()
    await page.emulate_media(reduced_motion="reduce")
    await page.goto(f"{quiet_app.url}/gallery")
    states = page.locator(f".theme--light .button-ground--{ground} .button-states")

    for variant in ("primary", "secondary", "quiet", "muted", "destructive", "confirm"):
        samples = states.locator(f".button--{variant}:not(.button--icon)")
        shown = {
            state: await samples.and_(page.locator(f"[data-state={state}]")).evaluate(LOOK)
            for state in ("rest", "hover", "pressed", "focus")
        }
        button = samples.and_(page.locator("[data-state=rest]"))
        assert len({str(look) for look in shown.values()}) == 4

        await button.hover()
        assert await button.evaluate(LOOK) == shown["hover"]
        await page.mouse.down()
        assert (await button.evaluate(LOOK))[:2] == shown["pressed"][:2]
        await page.mouse.up()
        await page.mouse.move(0, 0)
        await page.keyboard.press("Shift+Tab")
        await page.keyboard.press("Tab")
        assert await button.evaluate(LOOK) == shown["focus"]


async def test_a_touch_leaves_no_hover_colour_behind(quiet_app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(
            has_touch=True, is_mobile=True, reduced_motion="reduce"
        )
        page = await context.new_page()
        await page.goto(f"{quiet_app.url}/gallery")
        rest = page.locator("#buttons .button--primary[data-state=rest]").first
        hovered = page.locator("#buttons .button--primary[data-state=hover]").first
        before = (await rest.evaluate(LOOK))[0]

        await rest.tap()

        await expect(rest).to_have_css("background-color", before)
        assert (await hovered.evaluate(LOOK))[0] != before
        await chromium.close()
