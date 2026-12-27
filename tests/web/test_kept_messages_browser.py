import pytest
from playwright.async_api import APIResponse, Browser, Page, Route, expect

from applywell.db.connection import Database
from applywell.web.career_page import CHECK_PATH
from applywell.web.routes import check, overview, resume
from tests.conftest import eventually
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import RunningApp, after_the_quiet_moment
from tests.web.resume_uploads import account_of
from tests.web.test_lost_errors_browser import (
    UNAVAILABLE,
    WENT_WRONG,
    WORDS,
    Held,
    break_the_route,
    signed_in,
)
from tests.web.test_resume_browser import PDF

COUNT_MESSAGES = """() => {
  window.noticesShown = 0;
  new MutationObserver((changes) => {
    window.noticesShown += changes
      .flatMap((change) => [...change.addedNodes])
      .filter((node) => node.nodeType === Node.ELEMENT_NODE).length;
  }).observe(document.getElementById("notices"), { childList: true });
}"""

NOTE_REFRESHES = """() => {
  window.refreshed = [];
  document.addEventListener("htmx:afterRequest", ({ detail }) => {
    if (detail.requestConfig.verb === "get") {
      window.refreshed.push(detail.requestConfig.path.split("?")[0]);
    }
  });
}"""


async def refresh(page: Page, app: RunningApp, path: str) -> None:
    await page.evaluate("window.refreshed = []")
    app.context.broker.publish_to_everyone("refresh")
    await page.wait_for_function("path => window.refreshed.includes(path)", arg=path)


async def watch(held: Held) -> None:
    await held.page.evaluate(NOTE_REFRESHES)
    await held.page.evaluate(COUNT_MESSAGES)


async def times_said(page: Page) -> int:
    said: int = await page.evaluate("window.noticesShown")
    return said


@pytest.mark.parametrize("redrawn", [True, False])
@pytest.mark.parametrize("status", [500, 503])
async def test_a_failed_pause_is_still_told_after_a_refresh(
    chromium: Browser,
    quiet_app: RunningApp,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    redrawn: bool,
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await page.set_viewport_size({"width": 320, "height": 640})
    await watch(held)
    await held.hold("**/agent/pause")
    refreshes: list[tuple[Route, APIResponse]] = []

    async def hold_the_refresh(route: Route) -> None:
        refreshes.append((route, await route.fetch()))

    async def refresh_held() -> bool:
        return bool(refreshes)

    async def asked_again() -> bool:
        return len(refreshes) == 2

    notices = page.locator("#notices")
    button = page.locator("#agent-toggle")
    with monkeypatch.context() as patched:
        break_the_route(patched, overview, "set_paused", status)
        await button.press("Enter")
        await held.reached()
        if redrawn:
            sender = await page.query_selector("#agent-pause-form")
            assert sender
            await refresh(page, quiet_app, "/agent/status")
            assert not await sender.evaluate("form => form.isConnected")
        await page.route("**/agent/status", hold_the_refresh)
        quiet_app.context.broker.publish_to_everyone("refresh")
        await eventually(refresh_held)
        await held.routes.pop().continue_()
        await expect(notices).to_contain_text(WORDS[status])
        if not redrawn:
            # The failed press asks for the status too, which takes the place of the held refresh.
            await eventually(asked_again)
        await page.evaluate("window.refreshed = []")
        route, response = refreshes.pop()
        await route.fulfill(response=response)
        await page.wait_for_function("() => window.refreshed.includes('/agent/status')")

        await expect(notices).to_contain_text(WORDS[status])
        await expect(button).to_be_focused()
        assert await times_said(page) == 1

        await page.unroute("**/agent/status")
        await after_the_quiet_moment(page)
        await button.press("Enter")
        await held.reached()
        await held.routes.pop().continue_()
        await page.wait_for_function("() => window.noticesShown === 2")
        await expect(notices.locator(".notice")).to_have_count(1)

    await after_the_quiet_moment(page)
    await button.press("Enter")
    await held.reached()
    await held.routes.pop().continue_()

    await expect(button).to_have_accessible_name("Resume")
    # A box with only space in it has no size, so it counts as hidden, and still keeps its gap.
    await expect(notices).to_have_css("display", "none")
    assert held.errors == []


async def test_a_late_success_does_not_take_away_what_was_said_after_its_press(
    chromium: Browser, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await watch(held)
    answers: list[tuple[Route, APIResponse]] = []

    async def hold_the_answer(route: Route) -> None:
        answers.append((route, await route.fetch()))

    async def answer_held() -> bool:
        return bool(answers)

    await page.route("**/agent/pause", hold_the_answer)
    button = page.locator("#agent-toggle")
    await button.press("Enter")
    await eventually(answer_held)
    await refresh(page, quiet_app, "/agent/status")
    await expect(button).to_have_accessible_name("Resume")
    await after_the_quiet_moment(page)
    break_the_route(monkeypatch, overview, "set_paused", 500)
    await button.press("Enter")
    await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)

    route, response = answers.pop()
    async with page.expect_response("**/agent/pause"):
        await route.fulfill(response=response)
    await expect(page.locator("#agent-status .htmx-request")).to_have_count(0)

    await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)


@pytest.mark.parametrize("live", ["changes", "fails"])
async def test_a_failure_on_the_check_page_is_still_told_after_a_refresh(
    chromium: Browser,
    app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    live: str,
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Pruning"), skill("Grafting"))))
    held = await signed_in(chromium, app, CHECK_PATH)
    page = held.page
    await watch(held)
    button = page.locator("#confirm-all-form button")
    with monkeypatch.context() as patched:
        break_the_route(patched, check, "confirm_certain_facts", 500)
        await button.click()
        await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)

    if live == "changes":
        await read(database, account_id, checked(skills=(skill("Budding"),)), version=2)
    else:
        break_the_route(monkeypatch, check, "read_page", 503)
    await refresh(page, app, check.NEWS_PATH)

    await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)
    await expect(page.get_by_text(UNAVAILABLE)).to_have_count(0)
    assert await times_said(page) == 1
    assert held.errors == []


async def test_a_failed_upload_is_still_told_after_a_refresh(
    chromium: Browser, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await quiet_app.complete_basics()
    held = await signed_in(chromium, quiet_app, "/setup/resume")
    page = held.page
    await watch(held)
    break_the_route(monkeypatch, resume, "keep_resume", 500)
    await page.locator("#resume").set_input_files(PDF)
    await page.locator("#resume-form button[type=submit]").click()
    await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)

    await refresh(page, quiet_app, "/setup/resume/stored")

    await expect(page.locator("#notices")).to_contain_text(WENT_WRONG)
    assert await times_said(page) == 1
    assert held.errors == []


async def test_what_a_failed_refresh_said_goes_when_the_refresh_works_again(
    chromium: Browser, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    await quiet_app.complete_basics()
    held = await signed_in(chromium, quiet_app, "/setup/resume")
    page = held.page
    await watch(held)
    with monkeypatch.context() as patched:
        break_the_route(patched, resume, "find_resume", 503)
        await refresh(page, quiet_app, "/setup/resume/stored")
        await expect(page.locator("#notices")).to_contain_text(UNAVAILABLE)
        await refresh(page, quiet_app, "/setup/resume/stored")
        await expect(page.locator("#notices")).to_contain_text(UNAVAILABLE)
        assert await times_said(page) == 1

    await refresh(page, quiet_app, "/setup/resume/stored")

    await expect(page.locator("#notices")).to_have_css("display", "none")
    assert held.errors == []


@pytest.mark.parametrize("status", [500, 503])
async def test_the_status_is_asked_for_once_after_a_failed_press(
    chromium: Browser, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await watch(held)
    asked: list[str] = []
    page.on("request", lambda request: asked.append(request.method))
    break_the_route(monkeypatch, overview, "set_paused", status)
    break_the_route(monkeypatch, overview, "get_agent_state", 503)

    await page.locator("#agent-toggle").press("Enter")

    panel = page.locator("#agent-status")
    await expect(panel).to_contain_text("Cannot reach the database")
    await expect(page.locator("#notices")).to_contain_text(WORDS[status])
    # A request that led to another would have done so long before now.
    await after_the_quiet_moment(page)
    assert asked == ["POST", "GET"]
    assert await times_said(page) == 1
    assert held.errors == []
