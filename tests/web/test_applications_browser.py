from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Skill
from applywell.services.profile import save_user_fact
from applywell.web.application_form import field_name
from tests.graphs.test_application import EMAIL, ai
from tests.services.application_answers.asking import asked
from tests.web.conftest import RunningApp
from tests.web.test_applications import (
    AGREE,
    COVER_LETTER,
    GENDER,
    PAY,
    PRONOUNS,
    RESUME,
    ask,
    change_path,
    job,
    path,
    want,
)
from tests.web.test_check_browser import open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

__all__ = ["ai", "job"]

SMALL_TARGETS = """() => [...document.querySelectorAll("main a, main button, main label.choice")]
  .filter((item) => item.checkVisibility())
  .filter((item) => item.getBoundingClientRect().height < 44)
  .map((item) => item.textContent.trim())"""
LONG = asked("Expected salary " + "Unbroken" * 20, "long_text", field="question_long")


async def test_open_questions_are_answered_with_the_keyboard_alone(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, GENDER, AGREE)
    page = await open_signed_in(chromium, app, "/applications")
    await tab_to(page, page.get_by_role("link", name="Gardener"))
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_role("textbox", name="Pronouns"))
    await page.keyboard.type("they/them")
    await tab_to(page, page.get_by_role("radio", name="Woman"))
    await page.keyboard.press("Space")
    await tab_to(page, page.get_by_role("checkbox", name="I agree to the privacy notice"))
    await page.keyboard.press("Space")
    await tab_to(page, page.get_by_role("button", name="Save answers"))
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("Your answers are saved.")).to_be_visible()
    await expect(page.get_by_role("heading", name="Waiting for your approval")).to_be_visible()
    await page.close()


async def test_the_list_and_the_overview_follow_the_work_by_themselves(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    pages = [await open_signed_in(chromium, app, where) for where in ("/applications", "/")]
    await expect(pages[0].get_by_text("Being prepared")).to_be_visible()
    await expect(pages[1].get_by_text("Working on it now")).to_be_visible()

    await ask(database, ai, job, PRONOUNS)

    await expect(pages[0].get_by_role("heading", name="Needs your answers")).to_be_visible()
    await expect(pages[1].get_by_role("textbox", name="Pronouns")).to_be_visible()
    for page in pages:
        await page.close()


async def test_the_questions_appear_on_an_open_page_and_later_news_leaves_them_alone(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    page = await open_signed_in(chromium, app, path(job))
    await expect(page.get_by_text("Being prepared")).to_be_visible()

    await ask(database, ai, job, PRONOUNS, PAY)
    typed = page.get_by_role("textbox", name="Pronouns")
    await typed.fill("they/them")
    other = await open_signed_in(chromium, app, path(job))
    await other.get_by_role("textbox", name="salary").fill("Ask me")
    await other.get_by_role("button", name="Save answers").click()

    await expect(page.get_by_text("has changed since you opened it")).to_be_visible()
    await expect(typed).to_have_value("they/them")
    await page.get_by_role("link", name="Show it now").click()
    await expect(page.get_by_text("1 question is open.")).to_be_visible()
    await other.close()
    await page.close()


async def test_an_open_question_is_told_of_a_changed_profile(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    page = await open_signed_in(chromium, app, path(job))
    await page.get_by_role("textbox", name="Pronouns").fill("they/them")

    await save_user_fact(job.account_id, Skill(name="Pruning"), database=database)

    await expect(page.get_by_text("has changed since you opened it")).to_be_visible()
    await expect(page.get_by_role("textbox", name="Pronouns")).to_have_value("they/them")
    await page.close()


async def test_a_mistake_is_named_and_leads_to_its_field(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS, GENDER)
    page = await open_signed_in(chromium, app, path(job))
    await page.get_by_role("radio", name="Other").check()
    await page.get_by_role("button", name="Save answers").click()

    summary = page.locator("#error-summary")
    await expect(summary).to_be_focused()
    await summary.get_by_role("link").first.click()
    await expect(page.locator(f"#{field_name(GENDER)}-beside")).to_be_focused()
    await expect(page.get_by_role("radio", name="Other")).to_be_checked()
    await page.close()


async def test_the_pages_fit_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    ready = await want(app, database, "Unbroken" * 20)
    await ask(database, ai, job, EMAIL, PRONOUNS, GENDER, AGREE, LONG, RESUME, COVER_LETTER)
    await ask(database, ai, ready, EMAIL)
    page = await open_signed_in(chromium, app, "/applications")
    for where in ("/applications", path(job), path(ready), change_path(job, EMAIL), "/"):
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
