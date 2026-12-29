from playwright.async_api import Browser, Route, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.submissions import stop_submission
from applywell.schemas.applications import WantedJob
from applywell.schemas.form_entries import EntryProblem
from applywell.schemas.submission_states import Stop
from tests.db.test_submissions import approve_as_shown, claim, end
from tests.graphs.test_application import EMAIL, ai
from tests.web.conftest import RunningApp
from tests.web.test_applications import GENDER, ask, job, path, want
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_sending import begin

__all__ = ["ai", "job"]

DIFFERS = Stop(
    reason="page_differs",
    problems=(
        EntryProblem(
            question_id=GENDER.id, obstacle="not_offered", offered=("Unbroken" * 20, "Other")
        ),
        EntryProblem(question_id="new", obstacle="unanswered", asked="Do you have a licence?"),
    ),
)


async def test_an_application_is_approved_with_the_keyboard_and_followed_to_its_end(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL)
    page = await open_signed_in(chromium, app, path(job))
    await tab_to(page, page.get_by_role("button", name="Send this application"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_role("status").get_by_text("You have approved this")).to_be_visible()
    await expect(page.get_by_role("button", name="Do not send it yet")).to_be_visible()

    claimed = await claim(database, job)
    await begin(database, claimed)
    await expect(page.get_by_text("It is being sent right now.")).to_be_visible()
    await expect(page.get_by_role("button", name="Do not send it yet")).to_have_count(0)
    await end(database, claimed, "sent")
    await expect(page.get_by_role("heading", name="Sent", exact=True)).to_be_visible()
    await page.close()


async def test_news_that_comes_while_earlier_news_is_drawn_is_not_lost(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL)
    assert await approve_as_shown(database, job)
    claimed = await claim(database, job)
    page = await open_signed_in(chromium, app, path(job))
    await expect(page.get_by_role("button", name="Do not send it yet")).to_be_visible()

    async def answer_late(route: Route) -> None:
        response = await route.fetch()
        async with page.expect_event("console", lambda message: message.text == "news"):
            await end(database, claimed, "sent")
        await route.fulfill(response=response)

    await page.evaluate(
        "document.body.addEventListener('sse:applications', () => console.info('news'))"
    )
    await page.route("**/news?*", answer_late, times=1)
    await begin(database, claimed)

    await expect(page.get_by_role("heading", name="Sent", exact=True)).to_be_visible()
    await page.close()


async def test_what_the_page_offers_stands_below_what_was_wrong_with_the_answer(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, EMAIL, GENDER.model_copy(update={"required": False}))
    assert await approve_as_shown(database, job)
    async with database.unit_of_work() as session:
        await stop_submission(session, await claim(database, job), DIFFERS)
    page = await open_signed_in(chromium, app, path(job))
    said = page.get_by_text("The page does not offer your answer. It offers:")
    offered = page.get_by_role("listitem").get_by_text("Other", exact=True)
    for width in (320, 768, 1440):
        await page.set_viewport_size({"width": width, "height": 900})
        words, offer = await said.bounding_box(), await offered.bounding_box()
        assert words is not None
        assert offer is not None
        assert offer["y"] >= words["y"] + words["height"], width
        assert words["x"] <= offer["x"] <= words["x"] + 60, width
    await page.close()


async def test_the_pages_about_sending_fit_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    unconfirmed, approved = [await want(app, database, title) for title in ("Baker", "Cook")]
    await ask(database, ai, job, EMAIL, GENDER.model_copy(update={"required": False}))
    for other in (unconfirmed, approved):
        await ask(database, ai, other, EMAIL)
    for wanted in (job, unconfirmed, approved):
        assert await approve_as_shown(database, wanted)
    async with database.unit_of_work() as session:
        await stop_submission(session, await claim(database, job), DIFFERS)
    claimed = await claim(database, unconfirmed)
    await begin(database, claimed)
    await end(database, claimed, "unconfirmed")
    page = await open_signed_in(chromium, app, "/applications")
    for where in ("/applications", path(job), path(unconfirmed), path(approved), "/"):
        await page.goto(app.url + where)
        for text_size in ("100%", "200%"):
            for width in (320, 768, 1440):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.evaluate(
                    "size => document.documentElement.style.fontSize = size", text_size
                )
                assert await page.evaluate(SIDEWAYS) == 0, (where, text_size, width)
                assert await page.evaluate(SMALL_TARGETS) == [], (where, text_size, width)
    await page.close()
