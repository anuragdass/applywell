import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable

import pytest
from playwright.async_api import (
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
from applywell.web.routes import overview
from tests.conftest import eventually
from tests.tcp_link import TcpLink
from tests.web.conftest import EMAIL, PASSWORD, RunningApp, running_app

CONNECTIONS_PER_HOST = 6
RECORD_A_SWAP = (
    """document.addEventListener("htmx:afterSettle", () => { window.swapped = true; });"""
)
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
    await app.complete_basics()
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
    await expect(page.locator(".button__busy")).to_be_hidden()
    await held.pop().continue_()

    await page.get_by_role("button", name="Resume").click()
    await eventually(holding)

    await expect(page.locator(".button__busy")).to_be_visible()
    await held.pop().continue_()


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
    await expect(page.get_by_role("heading", name="Basics")).to_be_visible()
    await fill_basics(page)
    await page.get_by_role("button", name="Save and continue").press("Enter")
    await expect(page.get_by_role("heading", name="Overview")).to_be_visible()
    for _ in range(3):
        await open_streams(quiet_app, 1)
        await page.get_by_role("button", name="Sign out").click()
        await expect(page).to_have_url(f"{quiet_app.url}/login")
        await open_streams(quiet_app, 0)
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page.get_by_role("heading", name="Overview")).to_be_visible()

    assert errors == []


async def test_a_second_person_joins_and_each_keeps_their_own_agent(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    page = await browser.new_page()
    await page.goto(f"{quiet_app.url}/")
    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("link", name="Overview").click()
    await page.get_by_role("button", name="Pause").click()
    await expect(page.get_by_role("button", name="Resume")).to_be_visible()
    await page.get_by_role("button", name="Sign out").click()

    await page.get_by_role("link", name="Create an account").press("Enter")
    await page.get_by_label("Email address").fill("second@example.com")
    await password_field(page).fill(PASSWORD)
    await page.get_by_role("button", name="Create account").click()
    await page.get_by_role("link", name="Overview").click()

    await expect(page.get_by_role("button", name="Pause")).to_be_visible()
    await page.get_by_role("button", name="Sign out").click()
    await fill_access_form(page)
    await page.get_by_role("button", name="Sign in").click()
    await page.get_by_role("link", name="Overview").click()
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

    await page.get_by_role("checkbox", name="Show password").press("Space")
    await expect(field).to_have_attribute("type", "text")
    await page.get_by_role("checkbox", name="Show password").press("Space")

    await expect(field).to_have_attribute("type", "password")


async def test_without_javascript_there_is_no_show_password_control_and_sign_up_works(
    quiet_app: RunningApp,
) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=False)
        await page.goto(f"{quiet_app.url}/signup")
        await expect(page.get_by_text("Show password")).to_be_hidden()

        await fill_access_form(page)
        await page.get_by_role("button", name="Create account").click()

        await expect(page.get_by_role("heading", name="Basics")).to_be_visible()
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


# Playwright cannot read a page whose navigation is pending, so the page reports each submit.
SUBMIT_REPORT = "submit-report "
REPORT_SUBMITS = f"""window.addEventListener("submit", (event) => {{
  const button = event.target.querySelector("button[type=submit]");
  const busy = event.target.querySelector(".button__busy");
  console.log("{SUBMIT_REPORT}" + JSON.stringify([
    event.defaultPrevented,
    getComputedStyle(busy).visibility,
    busy.textContent.trim(),
    button.ariaDisabled,
  ]));
}})"""
# A submit that leads nowhere, as when the person stops the page from loading.
STAY_ON_THE_PAGE = """window.addEventListener("submit", (event) => event.preventDefault())"""
BUSY_STATE = """() => [
  getComputedStyle(document.querySelector(".button__busy")).visibility,
  document.querySelector("form button[type=submit]").ariaDisabled,
]"""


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
    submits: list[str] = []

    def record(message: ConsoleMessage) -> None:
        # Chromium writes messages of its own here, such as one about autofocus when it is busy.
        if message.text.startswith(SUBMIT_REPORT):
            submits.append(message.text.removeprefix(SUBMIT_REPORT))

    page.on("console", record)
    await page.add_init_script(REPORT_SUBMITS)
    await page.goto(f"{quiet_app.url}/signup")
    await fill_access_form(page)

    async def both_reported() -> bool:
        return len(submits) == 2

    try:
        await submit_twice(page)
        await eventually(both_reported, 5)
    finally:
        release.set()

    busy = ["visible", "Creating account", "true"]
    assert [json.loads(submit) for submit in submits] == [[False, *busy], [True, *busy]]
    await expect(page.get_by_role("heading", name="Basics")).to_be_visible()
    async with database.unit_of_work() as session:
        assert await session.scalar(select(func.count(AccountRecord.id))) == 1
        assert await session.scalar(select(func.count(AccountSessionRecord.id))) == 1


async def test_the_form_works_again_after_a_failed_connection_and_back(
    browser: BrowserContext, quiet_app: RunningApp
) -> None:
    await quiet_app.complete_basics()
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

        await expect(page.get_by_role("heading", name="Overview")).to_be_visible()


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

        async def offline() -> bool:
            return app.context.presence.status is WorkerStatus.OFFLINE

        await eventually(offline)
        await browser.grant_permissions(["clipboard-read", "clipboard-write"], origin=app.url)
        await browser.add_init_script(RECORD_A_SWAP)
        page = await open_dashboard(browser, app)

        async def refreshed() -> bool:
            return bool(await page.evaluate("window.swapped === true"))

        # Opening the stream replaces the status once, and the button with it.
        await eventually(refreshed)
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
    async def exhausted(*_: object) -> AgentState:
        raise exc.TimeoutError("QueuePool limit reached")

    page = await open_dashboard(browser, quiet_app)
    await open_streams(quiet_app, 1)
    with monkeypatch.context() as patched:
        patched.setattr(overview, "get_agent_state", exhausted)
        quiet_app.context.broker.publish_to_everyone("refresh")
        retry = page.get_by_role("button", name="Try again")
        await expect(retry).to_be_visible()

    await retry.press("Enter")

    await expect(page.get_by_text("Checking", exact=True)).to_be_visible()
    await expect(retry).to_be_hidden()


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
                  (font) => font.family.includes("Instrument Sans") && font.status === "loaded"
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

    for selector in (".field__input", ".exact", ".gallery__value", ".specimen__token", ".ink"):
        await expect(page.locator(selector).first).to_have_css("font-kerning", "none")
