from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.applications import WantedJob
from applywell.schemas.profile import WorkEligibility
from applywell.services.profile import save_job_preferences, save_work_eligibility
from applywell.web.application_form import field_name
from tests.db.test_resume_facts import claim, finish, upload
from tests.graphs.test_application import ai
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import RunningApp
from tests.web.test_applications import PRONOUNS, ask, job, path, save
from tests.web.test_check_browser import SMALL_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_jobs import PREFERENCES

__all__ = ["ai", "job"]

LONG = "Principal of-everything-that-has-one-very-long-hyphenated-name-and-goes-on"


async def fill_profile(app: RunningApp, database: Database) -> None:
    await app.complete_basics()
    account_id = await app.create_account()
    india = WorkEligibility.for_market("india", authorized=True, needs_sponsorship=False)
    await save_work_eligibility(account_id, [india], database=database)
    preferences = PREFERENCES.model_copy(update={"roles": (LONG, "W" * 80), "cities": ("Pune",)})
    await save_job_preferences(account_id, preferences, database=database)


async def test_a_country_is_added_with_the_keyboard_alone(
    chromium: Browser, app: RunningApp, database: Database
) -> None:
    await fill_profile(app, database)
    page = await open_signed_in(chromium, app, "/")
    await page.get_by_role("link", name="Profile", exact=True).focus()
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_role("link", name="Change About you"))
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_role("checkbox", name="United States"))
    await page.keyboard.press("Space")
    await tab_to(page, page.get_by_role("button", name="Save"))
    await page.keyboard.press("Enter")

    await expect(page).to_have_url(f"{app.url}/profile/work-eligibility?saved=basics")
    for question in ("us_authorized", "us_sponsorship"):
        await page.locator(f"input[name={question}][value=no]").check()
    await page.get_by_role("button", name="Save").press("Enter")

    await expect(page).to_have_url(f"{app.url}/profile?saved=work-eligibility")
    await expect(page.get_by_text("Your work permission is saved.")).to_be_visible()
    await expect(page.get_by_text("United States", exact=True)).to_have_count(2)
    await page.close()


async def test_the_profile_follows_the_reading_and_keeps_the_place_of_the_keyboard(
    chromium: Browser, app: RunningApp, database: Database
) -> None:
    await fill_profile(app, database)
    resume_id = await upload(database, await app.create_account())
    page = await open_signed_in(chromium, app, "/profile")
    await expect(page.get_by_text("Waiting to be read.")).to_be_visible()
    change = page.get_by_role("link", name="Change Jobs you want")
    await change.focus()

    held = await claim(database, resume_id)
    await expect(page.get_by_text("Being read now.")).to_be_visible()
    await finish(database, held, checked(skills=(skill("Pruning"),)))

    await expect(page.get_by_text("1 thing waits for you to check")).to_be_visible()
    await expect(change).to_be_focused()
    await page.close()


async def test_a_remembered_answer_appears_on_the_open_profile(
    chromium: Browser, app: RunningApp, database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask(database, ai, job, PRONOUNS)
    name = field_name(PRONOUNS)
    page = await open_signed_in(chromium, app, "/profile")
    remembered = page.get_by_role("heading", name="Your answers to employers")
    await expect(page.get_by_role("heading", name="Your profile")).to_be_visible()
    await expect(remembered).to_have_count(0)

    async with app.signed_in_client() as (client, token):
        await save(client, token, path(job), **{name: "they/them", f"{name}-everywhere": "yes"})

    await expect(remembered).to_be_visible()
    await page.close()


async def test_the_profile_fits_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database
) -> None:
    await fill_profile(app, database)
    page = await open_signed_in(chromium, app, "/profile")
    for text_size in ("100%", "200%"):
        for width in (320, 768, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
            assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
    await page.close()
