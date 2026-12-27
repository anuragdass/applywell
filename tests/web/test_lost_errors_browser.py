from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from itertools import product

import pytest
from playwright.async_api import Browser, Locator, Page, Route, async_playwright, expect
from sqlalchemy import exc

from applywell.db.connection import Database
from applywell.web.routes import check, jobs, overview, resume
from tests.conftest import eventually, expire_sessions
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import (
    RECORD_PRESSES_SENT,
    RunningApp,
    after_the_quiet_moment,
    the_answer_has_arrived,
)
from tests.web.resume_uploads import account_of
from tests.web.test_browser import RECORD_A_SWAP, settled
from tests.web.test_check_browser import fact, open_signed_in
from tests.web.test_jobs import add_jobs
from tests.web.test_resume_browser import PDF, TEXT_AS_PDF

OUT_OF_DATE = "This page was out of date."
NOT_VALID = "Something in the request was not valid."
WENT_WRONG = "Something went wrong"
UNAVAILABLE = "Temporarily unavailable"
NO_ANSWER = "may still have happened"
WORDS = {403: OUT_OF_DATE, 422: NOT_VALID, 500: WENT_WRONG, 503: UNAVAILABLE}

DRAW_AGAIN = """(shown, markup) => {
  const template = document.createElement("template");
  template.innerHTML = markup;
  const drawn = template.content.firstElementChild;
  shown.replaceWith(drawn);
  htmx.process(drawn);
}"""
SPOIL_THE_TOKEN = "form => { form.elements.csrf_token.value = 'stale' }"


@pytest.fixture
async def chromium() -> AsyncGenerator[Browser]:
    async with async_playwright() as playwright:
        launched = await playwright.chromium.launch()
        yield launched
        await launched.close()


@dataclass
class Held:
    """Requests stay open until the test lets them go."""

    page: Page
    routes: list[Route] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    async def hold(self, pattern: str) -> None:
        async def keep(route: Route) -> None:
            if route.request.method == "POST":
                self.routes.append(route)
            else:
                await route.continue_()

        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.route(pattern, keep)

    async def reached(self, count: int = 1) -> None:
        async def held() -> bool:
            return len(self.routes) == count

        await eventually(held)


async def signed_in(chromium: Browser, app: RunningApp, path: str) -> Held:
    page = await open_signed_in(chromium, app, path)
    await page.add_init_script(RECORD_PRESSES_SENT)
    await page.add_init_script(RECORD_A_SWAP)
    await page.reload()
    # An open dashboard draws its status again as soon as its stream opens.
    if path == "/":
        await settled(page)
    return Held(page)


def break_the_route(
    monkeypatch: pytest.MonkeyPatch, module: object, name: str, status: int
) -> None:
    async def broken(*_: object, **__: object) -> None:
        raise exc.TimeoutError("QueuePool limit reached") if status == 503 else RuntimeError

    monkeypatch.setattr(module, name, broken)


async def markup_of(area: Locator) -> str:
    markup: str = await area.evaluate("item => item.outerHTML")
    return markup


async def draw_again(area: Locator, markup: str) -> None:
    await area.evaluate(DRAW_AGAIN, markup)


async def draw_status_again(page: Page, app: RunningApp) -> None:
    sender = await page.query_selector("#agent-pause-form")
    assert sender
    app.context.broker.publish_to_everyone("refresh")
    await page.wait_for_function("form => !form.isConnected", arg=sender)


async def assert_told_once(message: Locator, words: str) -> None:
    await expect(message).to_contain_text(words)
    await expect(message).to_be_in_viewport(ratio=0.99)
    await expect(message.page.get_by_text(words)).to_have_count(1)


async def assert_works_again(button: Locator, path: str) -> None:
    await expect(button).not_to_have_attribute("aria-disabled", "true")
    await expect(button.page.locator(".button--busy")).to_have_count(0)
    await after_the_quiet_moment(button.page)
    async with button.page.expect_request(lambda request: path in request.url):
        await button.click()


@pytest.mark.parametrize("case", [*product((403, 500, 503), (True, False))])
async def test_a_failed_pause_is_told(
    chromium: Browser,
    quiet_app: RunningApp,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, bool],
) -> None:
    status, redrawn = case
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await held.hold("**/agent/pause")
    button = page.locator("#agent-toggle")
    if status == 403:
        await page.locator("#agent-pause-form").evaluate(SPOIL_THE_TOKEN)
    else:
        break_the_route(monkeypatch, overview, "set_paused", status)
    await button.click()
    await held.reached()
    if redrawn:
        await draw_status_again(page, quiet_app)

    await held.routes.pop().continue_()

    await assert_told_once(page.locator("#notices"), WORDS[status])
    await assert_works_again(button, "/agent/pause")
    assert held.errors == []


@pytest.mark.parametrize("redrawn", [True, False])
async def test_a_failed_try_again_is_told_in_the_status(
    chromium: Browser, quiet_app: RunningApp, monkeypatch: pytest.MonkeyPatch, redrawn: bool
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    retry = page.get_by_role("button", name="Try again")
    with monkeypatch.context() as patched:
        break_the_route(patched, overview, "get_agent_state", 503)
        quiet_app.context.broker.publish_to_everyone("refresh")
        await expect(retry).to_be_visible()
    await after_the_quiet_moment(page)
    presses: list[Route] = []

    async def hold_the_press(route: Route) -> None:
        if route.request.headers["hx-trigger"] == "status-retry-form":
            presses.append(route)
        else:
            await route.continue_()

    async def holding() -> bool:
        return bool(presses)

    await page.route("**/agent/status", hold_the_press)
    await retry.press("Enter")
    await eventually(holding)
    if redrawn:
        quiet_app.context.broker.publish_to_everyone("refresh")
        await page.locator("#agent-toggle").focus()

    break_the_route(monkeypatch, overview, "get_agent_state", 503)
    asked_again: list[str] = []
    page.on("request", lambda request: asked_again.append(request.url))
    await presses[0].continue_()

    await assert_told_once(page.locator("#agent-status"), "Cannot reach the database")
    await expect(page.locator("#notices")).to_be_empty()
    focused = page.locator("#agent-status .status__label") if redrawn else retry
    await expect(focused).to_be_focused()
    # A request that the failure led to would have been made long before now.
    await after_the_quiet_moment(page)
    assert asked_again == []


@pytest.mark.parametrize("case", [*product((403, 422, 500, 503), (True, False))])
async def test_a_failed_choice_on_a_job_is_told_on_its_card(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, bool],
) -> None:
    status, redrawn = case
    await quiet_app.complete_setup()
    job_ids = await add_jobs(database, *[f"Gardener {number}" for number in range(25)])
    held = await signed_in(chromium, quiet_app, "/jobs")
    page = held.page
    await page.set_viewport_size({"width": 390, "height": 640})
    await held.hold("**/decision")
    card = page.locator(f"#job-{job_ids[19]}")
    skip = card.locator("button[value=skip]")
    pristine = await markup_of(card)
    if status == 403:
        await card.locator("form").evaluate(SPOIL_THE_TOKEN)
    if status in (500, 503):
        break_the_route(monkeypatch, jobs, "decide_on_job", status)
    await skip.evaluate("item => item.scrollIntoView({ block: 'end' })")
    await skip.click()
    await held.reached()
    if redrawn:
        await draw_again(card, pristine)

    route = held.routes.pop()
    sent = route.request.post_data or ""
    if status == 422:
        sent = sent.replace("decision=skip", "decision=later")
    await route.continue_(post_data=sent)

    await assert_told_once(card.get_by_role("alert"), WORDS[status])
    await expect(skip).to_be_in_viewport(ratio=0.99)
    await expect(page.locator("#notices")).to_be_empty()
    await assert_works_again(skip, "/decision")
    assert held.errors == []


@pytest.mark.parametrize("case", [*product((403, 422, 500, 503), (True, False))])
async def test_a_failed_confirmation_is_told_on_its_fact(
    chromium: Browser,
    app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, bool],
) -> None:
    status, redrawn = case
    await app.complete_setup()
    await read(database, await account_of(app), checked(skills=(skill("Pruning"),)))
    held = await signed_in(chromium, app, check.CHECK_PATH)
    page = held.page
    await held.hold("**/confirm")
    item = fact(page, "Pruning")
    button = page.get_by_role("button", name="This is right for Pruning")
    pristine = await markup_of(item)
    if status == 403:
        await item.locator("form").first.evaluate(SPOIL_THE_TOKEN)
    if status in (500, 503):
        break_the_route(monkeypatch, check, "confirm_fact", status)
    await button.click()
    await held.reached()
    if redrawn:
        await draw_again(item, pristine)

    route = held.routes.pop()
    sent = route.request.post_data or ""
    if status == 422:
        sent = sent.replace("seen=", f"seen={'x' * 200}")
    await route.continue_(post_data=sent)

    await assert_told_once(item.get_by_role("alert"), WORDS[status])
    await expect(page.locator("#notices")).to_be_empty()
    await assert_works_again(button, "/confirm")
    assert held.errors == []


@pytest.mark.parametrize("case", [*product((403, 422, 500, 503), (True, False))])
async def test_a_failed_upload_is_told(
    chromium: Browser,
    quiet_app: RunningApp,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[int, bool],
) -> None:
    status, redrawn = case
    await quiet_app.complete_basics()
    held = await signed_in(chromium, quiet_app, "/setup/resume")
    page = held.page
    await held.hold("**/setup/resume")
    form = page.locator("#resume-form")
    button = form.locator("button[type=submit]")
    pristine = await markup_of(form)
    await page.locator("#resume").set_input_files(TEXT_AS_PDF if status == 422 else PDF)
    if status == 403:
        await form.evaluate(SPOIL_THE_TOKEN)
    if status in (500, 503):
        break_the_route(monkeypatch, resume, "keep_resume", status)
    await button.click()
    await held.reached()
    if redrawn:
        await draw_again(form, pristine)

    await held.routes.pop().continue_()

    if status == 422:
        await assert_told_once(page.locator("#resume-error"), "was not kept")
        await expect(page.locator("#notices")).to_be_empty()
        await expect(page.locator("#resume")).to_be_focused()
    else:
        await assert_told_once(page.locator("#notices"), WORDS[status])
    await expect(form).to_have_count(1)
    await expect(button).not_to_have_attribute("aria-disabled", "true")
    await page.locator("#resume").set_input_files(PDF)
    await assert_works_again(button, "/setup/resume")
    assert held.errors == []


async def test_one_failure_among_two_open_requests_is_told_on_its_own_card(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await quiet_app.complete_setup()
    first_id, second_id = await add_jobs(database, "Gardener", "Baker")
    held = await signed_in(chromium, quiet_app, "/jobs")
    page = held.page
    await held.hold("**/decision")
    first, second = page.locator(f"#job-{first_id}"), page.locator(f"#job-{second_id}")
    pristine = await markup_of(first)
    await first.locator("button[value=skip]").click()
    await second.locator("button[value=skip]").click()
    await held.reached(2)
    await draw_again(first, pristine)
    break_the_route(monkeypatch, jobs, "decide_on_job", 500)

    await held.routes[0].continue_()

    await assert_told_once(first.get_by_role("alert"), WENT_WRONG)
    await expect(second.get_by_role("alert")).to_be_empty()
    await expect(second.locator(".button--busy")).to_have_count(1)
    monkeypatch.undo()
    await held.routes[1].continue_()
    await expect(second).to_contain_text("Skipped")
    await expect(first.get_by_role("alert")).to_contain_text(WENT_WRONG)


@pytest.mark.parametrize("gone", ["#job-{} .job__decision", "#job-{}", ".job-list"])
async def test_a_failure_whose_own_place_is_gone_is_told_at_the_top_and_shown(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    gone: str,
) -> None:
    await quiet_app.complete_setup()
    job_ids = await add_jobs(database, *[f"Gardener {number}" for number in range(25)])
    held = await signed_in(chromium, quiet_app, "/jobs")
    page = held.page
    await page.set_viewport_size({"width": 390, "height": 640})
    await held.hold("**/decision")
    break_the_route(monkeypatch, jobs, "decide_on_job", 500)
    await page.locator(f"#job-{job_ids[19]} button[value=skip]").click()
    await held.reached()
    await page.locator(gone.format(job_ids[19])).evaluate("item => item.remove()")

    await held.routes.pop().continue_()

    await assert_told_once(page.locator("#notices"), WENT_WRONG)
    assert held.errors == []


@pytest.mark.parametrize(
    ("status", "content_type", "body"),
    [(502, "text/plain", "Bad Gateway"), (500, "text/html", "")],
)
async def test_an_answer_that_is_not_the_applications_is_reported_as_none(
    chromium: Browser, quiet_app: RunningApp, status: int, content_type: str, body: str
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await held.hold("**/agent/pause")
    await page.locator("#agent-toggle").click()
    await held.reached()
    await draw_status_again(page, quiet_app)

    await held.routes.pop().fulfill(status=status, content_type=content_type, body=body)

    await assert_told_once(page.locator("#notices"), NO_ANSWER)
    await expect(page.get_by_text("Bad Gateway")).to_have_count(0)
    await expect(page.locator("#agent-toggle")).to_have_accessible_name("Pause")
    await assert_works_again(page.locator("#agent-toggle"), "/agent/pause")
    assert held.errors == []


async def test_a_press_whose_session_ended_leads_to_sign_in_when_its_form_is_gone(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await quiet_app.complete_setup()
    held = await signed_in(chromium, quiet_app, "/")
    page = held.page
    await held.hold("**/agent/pause")
    await page.locator("#agent-toggle").click()
    await held.reached()
    await draw_status_again(page, quiet_app)
    await expire_sessions(database)

    await held.routes.pop().continue_()

    await expect(page).to_have_url(f"{quiet_app.url}/login?expired=1")
    await expect(page.get_by_text("Your session ended. Sign in again.")).to_be_visible()
    assert held.errors == []


async def test_a_lost_upload_is_told_when_its_form_is_gone(
    chromium: Browser, quiet_app: RunningApp
) -> None:
    await quiet_app.complete_basics()
    held = await signed_in(chromium, quiet_app, "/setup/resume")
    page = held.page
    await held.hold("**/setup/resume")
    form = page.locator("#resume-form")
    pristine = await markup_of(form)
    await page.locator("#resume").set_input_files(PDF)
    await form.locator("button[type=submit]").click()
    await held.reached()
    await draw_again(form, pristine)

    await held.routes.pop().abort()

    await assert_told_once(page.locator("#notices"), NO_ANSWER)
    await expect(page.locator("#announcer")).not_to_contain_text("connection was lost")
    assert held.errors == []


async def test_a_successful_answer_to_a_card_that_is_gone_is_no_error(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await quiet_app.complete_setup()
    [job_id] = await add_jobs(database, "Gardener")
    held = await signed_in(chromium, quiet_app, "/jobs")
    page = held.page
    await held.hold("**/decision")
    card = page.locator(f"#job-{job_id}")
    pristine = await markup_of(card)
    await card.locator("button[value=skip]").click()
    await held.reached()
    await draw_again(card, pristine)

    await held.routes.pop().continue_()
    await the_answer_has_arrived(page)

    await expect(page.get_by_role("alert").filter(has_text="Applywell")).to_have_count(0)
    await expect(page.locator("#notices")).to_be_empty()
    await expect(card.get_by_role("alert")).to_be_empty()
    await expect(card.locator("button[value=skip]")).not_to_have_attribute("aria-disabled", "true")
    assert held.errors == []
