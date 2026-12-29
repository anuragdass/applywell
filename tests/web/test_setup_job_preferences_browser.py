import pytest
from playwright.async_api import Page, ViewportSize, async_playwright, expect

from applywell.services.profile import read_job_preferences
from tests.web.conftest import EMAIL, PASSWORD, RunningApp
from tests.web.test_browser import fill_access_form, fill_basics
from tests.web.test_setup_browser import (
    answer_work_questions,
    assert_no_sideways_scroll,
    sign_up_to_basics,
    skip_the_resume,
)
from tests.web.test_setup_job_preferences import add_resume

PHONE_SCREEN = ViewportSize(width=320, height=640)


async def reach_job_preferences(page: Page, app: RunningApp) -> None:
    await sign_up_to_basics(page, app)
    await fill_basics(page)
    await page.get_by_role("button", name="Save and continue").click()
    await skip_the_resume(page, app)
    await answer_work_questions(page, "India", authorized="Yes", sponsorship="No")
    await page.get_by_role("button", name="Save and continue").click()
    await expect(page).to_have_url(f"{app.url}/setup/job-preferences")


async def test_a_new_person_finishes_setup_and_changes_the_answers_later(
    app: RunningApp,
) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await reach_job_preferences(page, app)
        await assert_no_sideways_scroll(page)
        roles = page.get_by_label("Roles you are looking for")
        await roles.fill("Backend engineer\nData analyst")
        await page.get_by_label("Senior", exact=True).check()
        await page.get_by_label("Remote", exact=True).check()
        await page.get_by_label("No", exact=True).check()
        await page.get_by_role("button", name="Save and continue").click()

        await expect(page).to_have_url(f"{app.url}/")
        await expect(page.get_by_role("link", name="Say which jobs you want")).to_have_count(0)
        await page.get_by_role("link", name="Settings").click()
        await page.get_by_role("button", name="Sign out").click()
        await page.get_by_label("Email address").fill(EMAIL)
        await page.get_by_label("Password", exact=True).fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{app.url}/")
        await page.goto(f"{app.url}/setup/job-preferences")
        await expect(roles).to_have_value("Backend engineer\nData analyst")
        await expect(page.get_by_label("Senior", exact=True)).to_be_checked()
        await expect(page.get_by_role("button", name="Skip for now")).to_have_count(0)
        await roles.fill("Designer")
        await page.get_by_role("button", name="Save and continue").click()
        await expect(page).to_have_url(f"{app.url}/")
        await chromium.close()

    account_id = await app.create_account()
    stored = await read_job_preferences(account_id, database=app.context.database)
    assert stored is not None
    assert stored.roles == ("Designer",)


@pytest.mark.parametrize("width", [320, 768, 1440])
async def test_without_javascript_and_by_keyboard_a_mistake_is_shown_and_corrected(
    app: RunningApp, width: int
) -> None:
    await app.complete_basics()
    await app.skip_resume()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(
            viewport=ViewportSize(width=width, height=800), java_script_enabled=False
        )
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").press("Enter")
        await page.goto(f"{app.url}/setup/job-preferences")

        roles = page.get_by_label("Roles you are looking for")
        await roles.focus()
        await page.keyboard.type("123\n" + "x" * 150)
        await page.get_by_role("button", name="Save and continue").press("Enter")

        await expect(page.get_by_role("group", name="3 things to correct")).to_be_focused()
        await expect(roles).to_have_value("123\n" + "x" * 150)
        await assert_no_sideways_scroll(page)

        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await roles.press("ControlOrMeta+a")
        await page.keyboard.type("Designer")
        await page.get_by_label("Hybrid", exact=True).press("Space")
        await page.get_by_label("Yes", exact=True).press("Space")
        await page.get_by_role("button", name="Save and continue").press("Enter")

        await expect(page).to_have_url(f"{app.url}/setup/work-eligibility")
        await chromium.close()

    account_id = await app.create_account()
    assert await read_job_preferences(account_id, database=app.context.database)


async def test_skip_for_now_leads_to_the_overview_with_a_way_back(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await reach_job_preferences(page, app)

        await page.get_by_role("button", name="Skip for now").click()

        await expect(page).to_have_url(f"{app.url}/")
        await assert_no_sideways_scroll(page)
        await add_resume(app)
        await page.reload()
        await page.get_by_role("link", name="Say which jobs you want").click()
        await expect(page).to_have_url(f"{app.url}/profile/job-preferences")
        await chromium.close()
