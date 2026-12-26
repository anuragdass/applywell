from collections.abc import Awaitable, Callable
from contextlib import suppress

import pytest
from playwright.async_api import (
    BrowserContext,
    FilePayload,
    FloatRect,
    Page,
    Route,
    ViewportSize,
    async_playwright,
    expect,
)
from pydantic import SecretStr
from sqlalchemy import func, update

from applywell.clients.chat_model import ModelProviderError
from applywell.db.models import ResumeRecord
from applywell.db.resumes import remove_resume
from applywell.schemas.llm import Provider
from applywell.schemas.stored_resumes import ResumeState
from applywell.services.profile import (
    confirm_fact,
    read_confirmed_facts,
    read_facts_including_unconfirmed,
)
from applywell.services.resume_facts import NoFactsFoundError
from applywell.services.resume_reading import read_claimed_resume
from applywell.services.resumes import keep_resume
from applywell.web.resume_wording import (
    FIRST_FILE,
    NEW_FILE,
    READ_AGAIN,
    READ_AGAIN_SAYS,
    REPLACED_MEANWHILE,
    STATE_SENTENCES,
)
from tests.conftest import eventually
from tests.services.reading_samples import ANSWER, FILES, ITEMS
from tests.services.resume_facts.fake_model import UseModel, items_reply, reply
from tests.tcp_link import TcpLink
from tests.web.conftest import RunningApp
from tests.web.resume_uploads import PATH, account_of, stored
from tests.web.test_browser import fill_access_form, open_streams
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import TEXT_AS_PDF, choose, press
from tests.web.test_resume_live import claim

WAITING = STATE_SENTENCES[ResumeState.WAITING]
BEING_READ = STATE_SENTENCES[ResumeState.BEING_READ]
READ = STATE_SENTENCES[ResumeState.READ]
FAILED = STATE_SENTENCES[ResumeState.FAILED]
RESUME: FilePayload = {"name": "cv.pdf", "mimeType": "application/pdf", "buffer": FILES["pdf"]}
OTHER_FILE: FilePayload = {
    "name": "second.docx",
    "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "buffer": FILES["docx"],
}
REPORT_ANNOUNCEMENTS = """() => {
  window.announced = [];
  const announcer = document.getElementById("announcer");
  new MutationObserver(() => window.announced.push(announcer.textContent))
    .observe(announcer, { childList: true });
}"""

type Meanwhile = Callable[[], Awaitable[object]]


async def nothing() -> None:
    return None


async def read(
    app: RunningApp,
    use_model: UseModel,
    meanwhile: Meanwhile = nothing,
    *,
    answer: dict[str, object] = ANSWER,
    failure: Exception | None = None,
) -> None:
    settings = app.settings.model_copy(
        update={"llm_model": "groq:openai/gpt-oss-120b", "llm_api_key": SecretStr("a-key")}
    )
    held = await claim(app)
    use_model(reply(answer), items_reply(*ITEMS), meanwhile=meanwhile, failure=failure)
    await read_claimed_resume(held, database=app.context.database, settings=settings)


async def open_resume_page(browser: BrowserContext, url: str) -> Page:
    page = await browser.new_page()
    await page.goto(f"{url}{PATH}")
    if "/login" in page.url:
        await fill_access_form(page)
        await press(page, "Sign in")
        await page.goto(f"{url}{PATH}")
    return page


async def send(page: Page, file: FilePayload, button: str = "Send and continue") -> None:
    await choose(page, file)
    await press(page, button)
    await page.wait_for_url("**/setup/work-eligibility")


async def test_an_open_page_follows_a_resume_from_upload_to_read(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    watching = await open_resume_page(browser, app.url)
    await watching.set_viewport_size(ViewportSize(width=320, height=640))
    sending = await open_resume_page(browser, app.url)
    await open_streams(app, 2)
    skip = watching.get_by_role("button", name="Skip for now")
    await expect(skip).to_be_visible()
    await watching.evaluate(REPORT_ANNOUNCEMENTS)
    await watching.evaluate("window.loaded = true")

    await send(sending, RESUME)

    status = watching.locator("#stored-resume [data-announce]")
    await expect(status).to_have_text(WAITING)
    await expect(watching.get_by_text("This page updates by itself.")).to_be_visible()
    await expect(watching.locator("#stored-resume noscript")).to_be_hidden()
    await expect(skip).to_be_hidden()

    async def while_reading() -> None:
        await expect(status).to_have_text(BEING_READ)

    await read(app, use_model, while_reading)

    await expect(status).to_have_text(READ)
    await expect(watching.get_by_text("This page updates by itself.")).to_be_hidden()
    # The words are on the page a moment before htmx has settled and they are read out.
    await watching.wait_for_function("window.announced.length >= 3")
    assert await watching.evaluate("window.announced") == [WAITING, BEING_READ, READ]
    assert await watching.evaluate("window.loaded")
    assert await watching.evaluate(SIDEWAYS) == 0


async def test_an_open_page_follows_a_wait_and_then_a_final_failure(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    page = await open_resume_page(browser, app.url)
    await send(await open_resume_page(browser, app.url), RESUME)
    status = page.locator("#stored-resume [data-announce]")
    await expect(status).to_have_text(WAITING)

    async def while_reading() -> None:
        await expect(status).to_have_text(BEING_READ)

    outage = ModelProviderError(Provider.GROQ, "InternalServerError", 503, None)
    with suppress(ModelProviderError):
        await read(app, use_model, while_reading, failure=outage)

    await expect(status).to_have_text(WAITING)

    async with app.context.database.unit_of_work() as session:
        await session.execute(update(ResumeRecord).values(next_reading_at=func.now()))
    with suppress(NoFactsFoundError):
        await read(app, use_model, while_reading, answer={})

    await expect(status).to_contain_text(FAILED)


async def test_an_update_leaves_alone_what_the_person_is_doing(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    await send(await open_resume_page(browser, app.url), RESUME)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    await page.get_by_text("Remove this resume").click()
    await choose(page, OTHER_FILE)
    confirm = page.get_by_role("button", name="Yes, remove it")
    await confirm.focus()
    await page.evaluate("window.form = document.getElementById('resume-form')")
    status = page.locator("#stored-resume [data-announce]")

    async def while_reading() -> None:
        await expect(status).to_have_text(BEING_READ)
        await expect(confirm).to_be_focused()

    await read(app, use_model, while_reading)

    await expect(status).to_have_text(READ)
    await expect(confirm).to_be_focused()
    await expect(confirm).to_be_visible()
    assert await page.evaluate("window.form === document.getElementById('resume-form')")
    assert await page.locator("#resume").evaluate("input => input.files[0].name") == "second.docx"


async def test_a_resume_removed_and_added_in_another_tab_comes_and_goes(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    await send(await open_resume_page(browser, app.url), RESUME)
    page = await open_resume_page(browser, app.url)
    other = await open_resume_page(browser, app.url)
    await open_streams(app, 2)
    panel = page.get_by_role("heading", name="Your resume")
    skip = page.get_by_role("button", name="Skip for now")
    await choose(page, OTHER_FILE)

    await other.get_by_text("Remove this resume").click()
    await press(other, "Yes, remove it")

    await expect(panel).to_have_count(0)
    await expect(skip).to_be_visible()
    await expect(page.locator("#announcer")).to_have_text("Your resume was removed.")

    await send(other, RESUME)

    await expect(panel).to_be_visible()
    await expect(skip).to_be_hidden()
    assert await page.locator("#resume").evaluate("input => input.files[0].name") == "second.docx"


async def keep(app: RunningApp, file: FilePayload = RESUME) -> None:
    account_id = await account_of(app)
    buffer = file["buffer"]
    await keep_resume(account_id, file["name"], buffer, database=app.context.database)


async def remove(app: RunningApp) -> None:
    account_id = await account_of(app)
    kept = await stored(app)
    assert kept is not None
    async with app.context.database.unit_of_work() as session:
        await remove_resume(session, account_id, kept.id)


async def open_slow_to_settle(browser: BrowserContext, app: RunningApp) -> Page:
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    # htmx starts what it has put in only once it has settled, so the gap is made wide.
    await page.evaluate("htmx.config.defaultSettleDelay = 1000")
    return page


async def test_a_removal_just_after_an_upload_is_not_missed(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    page = await open_slow_to_settle(browser, app)

    await keep(app)
    await expect(page.locator("section#stored-resume")).to_have_count(1)
    await remove(app)

    await expect(page.locator("section#stored-resume")).to_have_count(0)
    await expect(page.get_by_role("button", name="Skip for now")).to_be_visible()


async def test_an_upload_just_after_a_removal_is_not_missed(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    await keep(app)
    page = await open_slow_to_settle(browser, app)

    await remove(app)
    await expect(page.locator("section#stored-resume")).to_have_count(0)
    await keep(app)

    await expect(page.locator("section#stored-resume")).to_have_count(1)
    await expect(page.get_by_role("button", name="Skip for now")).to_be_hidden()


async def test_focus_stays_on_the_page_when_an_update_takes_its_control_away(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    await page.get_by_role("button", name="Skip for now").focus()

    await keep(app)

    await expect(page.get_by_role("heading", name="Your resume")).to_be_focused()

    await page.get_by_text("Remove this resume").click()
    await page.get_by_role("button", name="Yes, remove it").focus()

    await remove(app)

    await expect(page.locator("#resume")).to_be_focused()


async def test_the_form_is_named_for_what_is_stored_and_not_while_it_sends(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    label = page.locator("#resume-label")
    send_button = page.locator("#resume-form button[type=submit]")

    await keep(app)

    await expect(label).to_have_text("New resume")
    await expect(send_button).to_contain_text("Send new resume")
    await expect(send_button).to_have_class("button button--secondary")

    await remove(app)

    await expect(label).to_have_text("Resume")
    await expect(send_button).to_contain_text("Send and continue")
    await expect(send_button).to_have_class("button button--primary")

    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.route(f"**{PATH}", hold)
    await choose(page, OTHER_FILE)
    await send_button.click()
    await keep(app)
    await expect(page.get_by_role("heading", name="Your resume")).to_be_visible()

    await expect(label).to_have_text("Resume")


async def assert_form_is_named(page: Page, *, stored: bool) -> None:
    words = NEW_FILE if stored else FIRST_FILE
    button = page.locator("#resume-form button[type=submit]")
    await expect(page.locator("#resume-label")).to_have_text(words.label)
    await expect(button.locator(".button__content")).to_have_text(words.button)
    await expect(button).to_have_class(f"button button--{words.variant}")
    await expect(page.locator("main .button--primary:visible")).to_have_count(1)
    await expect(page.get_by_text("Choose “Send")).to_have_count(0)


async def lose_the_connection(route: Route) -> None:
    await route.abort()


async def fail_in_the_server(route: Route) -> None:
    await route.fulfill(status=500, headers={"HX-Reswap": "none"})


async def answer(route: Route) -> None:
    await route.continue_()


@pytest.mark.parametrize(
    ("file", "ending"),
    [
        (OTHER_FILE, lose_the_connection),
        (None, lose_the_connection),
        (OTHER_FILE, fail_in_the_server),
        (OTHER_FILE, None),
        (TEXT_AS_PDF, answer),
    ],
    ids=["connection lost", "nothing chosen", "server error", "stopped", "refused"],
)
@pytest.mark.parametrize("stored_before", [False, True], ids=["added meanwhile", "removed"])
async def test_a_send_that_fails_leaves_the_form_named_for_what_is_stored(
    app: RunningApp,
    browser: BrowserContext,
    stored_before: bool,
    file: FilePayload | None,
    ending: Callable[[Route], Awaitable[None]] | None,
) -> None:
    await app.complete_basics()
    if stored_before:
        await keep(app)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def sent() -> bool:
        return bool(held)

    await page.route(f"**{PATH}", hold)
    if file:
        await choose(page, file)
    await page.locator("#resume-form button[type=submit]").click()
    await eventually(sent)

    await (remove(app) if stored_before else keep(app))
    await expect(page.locator("section#stored-resume")).to_have_count(0 if stored_before else 1)
    if ending:
        await ending(held[0])
    else:
        await page.get_by_role("button", name="Stop sending").click()

    await assert_form_is_named(page, stored=not stored_before)


async def test_a_stored_file_whose_answer_is_lost_leaves_one_main_action(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)

    async def store_and_say_nothing(route: Route) -> None:
        await route.fetch(max_redirects=0)
        await expect(page.locator("section#stored-resume")).to_have_count(1)
        await route.abort()

    await page.route(f"**{PATH}", store_and_say_nothing)
    await choose(page, RESUME)
    await page.locator("#resume-form button[type=submit]").click()

    await expect(page.locator("#resume-error")).to_contain_text("The connection was lost")
    await assert_form_is_named(page, stored=True)


async def test_a_removal_is_refused_for_a_file_the_confirmation_did_not_name(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    await keep(app)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    await page.evaluate(REPORT_ANNOUNCEMENTS)
    await page.get_by_text("Remove this resume").click()
    await expect(page.locator("[data-remove-name]")).to_have_text(RESUME["name"])

    await keep(app, OTHER_FILE)

    await expect(page.locator("#stored-resume-details")).to_contain_text(OTHER_FILE["name"])
    await expect(page.locator("#announcer")).to_have_text(f"{OTHER_FILE['name']}. {WAITING}")

    await press(page, "Yes, remove it")

    await expect(page.get_by_role("alert").filter(has_text=REPLACED_MEANWHILE)).to_be_visible()
    await expect(page.locator("#stored-resume-details")).to_contain_text(OTHER_FILE["name"])

    await page.get_by_text("Remove this resume").click()
    await press(page, "Yes, remove it")

    await expect(page.locator("section#stored-resume")).to_have_count(0)


async def test_a_confirmation_opened_after_a_replacement_names_the_new_file(
    app: RunningApp, browser: BrowserContext
) -> None:
    await app.complete_basics()
    await keep(app)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)

    await keep(app, OTHER_FILE)
    await expect(page.locator("#stored-resume-details")).to_contain_text(OTHER_FILE["name"])
    await page.get_by_text("Remove this resume").click()
    await expect(page.locator("[data-remove-name]")).to_have_text(OTHER_FILE["name"])
    await press(page, "Yes, remove it")

    await expect(page.locator("section#stored-resume")).to_have_count(0)


async def test_a_page_that_lost_its_connection_catches_up(
    quiet_app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await quiet_app.complete_basics()
    await send(await open_resume_page(browser, quiet_app.url), RESUME)
    async with TcpLink("127.0.0.1", quiet_app.port) as link:
        page = await open_resume_page(browser, f"http://127.0.0.1:{link.port}")
        await open_streams(quiet_app, 1)
        status = page.locator("#stored-resume [data-announce]")
        await expect(status).to_have_text(WAITING)

        link.cut()
        await expect(page.get_by_text("Lost contact with")).to_be_visible()
        await read(quiet_app, use_model)
        await expect(status).to_have_text(WAITING)
        await link.restore()

        await expect(status).to_have_text(READ)
        await expect(page.get_by_text("Lost contact with")).to_be_hidden()


async def test_without_scripts_the_page_says_to_reload(app: RunningApp) -> None:
    await app.complete_basics()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=False)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await press(page, "Sign in")
        await send(page, RESUME)
        await page.goto(f"{app.url}{PATH}")

        # Playwright's text search passes over noscript, which this page shows.
        said = await page.locator("#stored-resume").inner_text()
        assert "Reload this page later" in said
        await expect(page.get_by_text("This page updates by itself.")).to_be_hidden()
        await chromium.close()


async def test_a_read_resume_is_read_again_from_the_page(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    await keep(app)
    await read(app, use_model)
    account_id = await account_of(app)
    database = app.context.database
    offered = await read_facts_including_unconfirmed(account_id, database=database)
    chosen = next(fact for fact in offered if fact.value.kind == "skill")
    await confirm_fact(account_id, chosen.id, database=database)
    confirmed = await read_confirmed_facts(account_id, database=database)
    page = await open_resume_page(browser, app.url)
    await page.set_viewport_size(ViewportSize(width=320, height=640))
    await open_streams(app, 1)
    button = page.get_by_role("button", name=READ_AGAIN)
    await expect(button).to_have_accessible_description(READ_AGAIN_SAYS)
    assert await page.evaluate(SIDEWAYS) == 0

    await button.focus()
    await page.keyboard.press("Enter")

    status = page.locator("#stored-resume [data-announce]")
    await expect(status).to_have_text(WAITING)
    await expect(button).to_have_count(0)
    await page.evaluate("window.loaded = true")
    await open_streams(app, 1)

    async def while_reading() -> None:
        await expect(status).to_have_text(BEING_READ)

    await read(app, use_model, while_reading)

    await expect(status).to_have_text(READ)
    await expect(button).to_be_visible()
    assert await page.evaluate("window.loaded")
    facts = await read_facts_including_unconfirmed(account_id, database=database)
    assert await read_confirmed_facts(account_id, database=database) == confirmed
    earlier = {fact.id for fact in offered}
    assert earlier.isdisjoint(fact.id for fact in facts if not fact.confirmed_at)
    assert len(facts) == len(offered)


async def test_a_resume_is_read_again_without_scripts(app: RunningApp, use_model: UseModel) -> None:
    await app.complete_basics()
    await keep(app)
    await read(app, use_model)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(java_script_enabled=False)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await press(page, "Sign in")
        await page.goto(f"{app.url}{PATH}")

        await press(page, READ_AGAIN)

        await expect(page).to_have_url(f"{app.url}{PATH}")
        await expect(page.locator("#stored-resume [data-announce]")).to_have_text(WAITING)
        await chromium.close()


async def test_a_live_refresh_leaves_the_focus_on_the_button(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    await keep(app)
    await read(app, use_model)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    button = page.get_by_role("button", name=READ_AGAIN)
    await button.focus()
    await button.evaluate("(element) => { element.dataset.before = 'true'; }")

    await page.locator("#resume-news").dispatch_event("sse:refresh")

    await expect(page.locator("[data-before]")).to_have_count(0)
    await expect(button).to_be_focused()
    await page.keyboard.press("Enter")
    await expect(page.locator("#stored-resume [data-announce]")).to_have_text(WAITING)


async def test_continue_stays_where_it_is_when_a_reading_finishes(
    app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await app.complete_basics()
    await keep(app)
    page = await open_resume_page(browser, app.url)
    await open_streams(app, 1)
    status = page.locator("#stored-resume [data-announce]")
    onward = page.get_by_role("link", name="Continue")
    seen: list[FloatRect | None] = []

    async def while_reading() -> None:
        await expect(status).to_have_text(BEING_READ)
        seen.append(await onward.bounding_box())

    await read(app, use_model, while_reading)
    await expect(status).to_have_text(READ)
    await expect(page.get_by_role("button", name=READ_AGAIN)).to_be_visible()

    assert seen[0] == await onward.bounding_box()


async def test_the_focus_stays_on_the_button_when_the_page_reconnects(
    quiet_app: RunningApp, browser: BrowserContext, use_model: UseModel
) -> None:
    await quiet_app.complete_basics()
    await keep(quiet_app)
    await read(quiet_app, use_model)
    async with TcpLink("127.0.0.1", quiet_app.port) as link:
        page = await open_resume_page(browser, f"http://127.0.0.1:{link.port}")
        await open_streams(quiet_app, 1)
        button = page.get_by_role("button", name=READ_AGAIN)
        await button.focus()
        await button.evaluate("(element) => { element.dataset.before = 'true'; }")

        link.cut()
        await expect(page.get_by_text("Lost contact with")).to_be_visible()
        await link.restore()

        await expect(page.get_by_text("Lost contact with")).to_be_hidden()
        await expect(page.locator("[data-before]")).to_have_count(0)
        await expect(button).to_be_focused()
