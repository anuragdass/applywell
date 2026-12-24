from collections.abc import AsyncGenerator, Callable

import pytest
from playwright.async_api import (
    BrowserContext,
    Page,
    Request,
    Route,
    async_playwright,
    expect,
)
from sqlalchemy import exc

from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.events import send_heartbeat
from applywell.schemas.agent import AgentState
from applywell.web.live.broker import LiveMessage
from applywell.web.routes import overview
from tests.conftest import eventually
from tests.tcp_link import TcpLink
from tests.web.conftest import RunningApp, running_app

CONNECTIONS_PER_HOST = 6
SET_HIDDEN = """hidden => {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}"""


@pytest.fixture
async def quiet_app(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(app_settings(heartbeat_timeout_seconds=600)) as app:
        yield app


@pytest.fixture
async def browser() -> AsyncGenerator[BrowserContext]:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context()
        context.set_default_timeout(10_000)
        yield context
        await chromium.close()


async def open_dashboard(context: BrowserContext, app: RunningApp) -> Page:
    page = await context.new_page()
    await page.goto(f"{app.url}/")
    if page.url.endswith("/login"):
        await page.get_by_label("Password").fill(app.settings.app_password.get_secret_value())
        await page.get_by_role("button", name="Sign in").click()
        await page.wait_for_url(f"{app.url}/")
    return page


async def set_hidden(page: Page, hidden: bool) -> None:
    await page.evaluate(SET_HIDDEN, hidden)


async def open_streams(app: RunningApp, count: int) -> None:
    async def reached() -> bool:
        return app.context.broker.subscriber_count == count

    await eventually(reached, 10)


async def pause(database: Database) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, True)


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
    browser: BrowserContext, quiet_app: RunningApp, database: Database
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    await set_hidden(page, True)
    await open_streams(quiet_app, 0)

    await pause(database)
    await set_hidden(page, False)

    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()
    await open_streams(quiet_app, 1)


async def test_a_page_kept_for_back_and_forward_releases_and_reopens_its_stream(
    browser: BrowserContext, quiet_app: RunningApp, database: Database
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)

    await page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))"
    )
    await open_streams(quiet_app, 0)
    await pause(database)
    await page.evaluate(
        "() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))"
    )

    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()
    await open_streams(quiet_app, 1)


async def test_a_hidden_tab_does_not_retry_a_refused_stream(
    browser: BrowserContext, quiet_app: RunningApp, database: Database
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
    await pause(database)
    await expect(page.get_by_text("Paused", exact=True)).to_be_visible()


async def test_only_the_submitted_form_shows_that_it_is_busy(
    browser: BrowserContext, quiet_app: RunningApp, database: Database
) -> None:
    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def holding() -> bool:
        return bool(held)

    await page.route("**/agent/**", hold)
    await pause(database)
    await eventually(holding)
    await expect(page.locator("#agent-status.htmx-request")).to_be_visible()
    await expect(page.locator(".button__busy")).to_be_hidden()
    await held.pop().continue_()

    await page.get_by_role("button", name="Resume").click()
    await eventually(holding)

    await expect(page.locator(".button__busy")).to_be_visible()
    await held.pop().continue_()


async def test_the_password_field_has_focus_before_and_after_a_wrong_password(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/login")
    field = page.get_by_label("Password")
    await expect(field).to_be_focused()

    await page.keyboard.type("not-the-password")
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("That password is not right")).to_be_visible()
    await expect(field).to_be_focused()
    await expect(field).to_have_attribute("aria-invalid", "true")


@pytest.mark.parametrize("hidden", [False, True])
async def test_an_open_page_says_that_its_session_ended(
    browser: BrowserContext,
    app_settings: Callable[..., Settings],
    database: Database,
    hidden: bool,
) -> None:
    async with running_app(app_settings(session_lifetime_seconds=3)) as app:
        page = await open_dashboard(browser, app)
        await open_streams(app, 1)
        if hidden:
            await set_hidden(page, True)
            await page.wait_for_timeout(4_000)
            await set_hidden(page, False)

        await expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()


async def test_the_restart_command_can_be_copied_with_the_keyboard(
    browser: BrowserContext, app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(heartbeat_timeout_seconds=0.5)) as app:
        await browser.grant_permissions(["clipboard-read", "clipboard-write"], origin=app.url)
        page = await open_dashboard(browser, app)
        copy = page.get_by_role("button", name="Copy command")

        await copy.press("Enter")

        await expect(page.get_by_role("button", name="Copied")).to_be_visible()
        copied = await page.evaluate("navigator.clipboard.readText()")

    assert copied == "docker compose restart redis worker beat"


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
    async def exhausted(_: object) -> AgentState:
        raise exc.TimeoutError("QueuePool limit reached")

    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    with monkeypatch.context() as patched:
        patched.setattr(overview, "get_agent_state", exhausted)
        quiet_app.context.broker.publish(LiveMessage(event="refresh"))
        retry = page.get_by_role("button", name="Try again")
        await expect(retry).to_be_visible()

    await retry.press("Enter")

    await expect(page.get_by_text("Checking", exact=True)).to_be_visible()
    await expect(retry).to_be_hidden()
