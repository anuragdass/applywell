from uuid import UUID

import pytest
from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from tests.job_feeds import greenhouse_job
from tests.services.test_added_companies import refused
from tests.services.test_job_boards import feed, refresh
from tests.web.conftest import RunningApp
from tests.web.test_check_browser import SMALL_TARGETS, open_signed_in, tab_to
from tests.web.test_companies import LINK, NAME, PATH, account, board_ids
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press

__all__ = ["account"]


async def test_a_company_is_added_with_the_keyboard_and_its_jobs_appear_by_themselves(
    chromium: Browser, app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    page = await open_signed_in(chromium, app, PATH)
    await tab_to(page, page.get_by_label("Link to its list of jobs"))
    await page.keyboard.type(LINK)
    await page.keyboard.press("Tab")
    await page.keyboard.type(NAME)
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("The company is added.")).to_be_visible()
    card = page.locator("li.fact").filter(has_text=NAME)
    await expect(card).to_contain_text("Its jobs are being read.")

    [board_id] = await board_ids(database)
    await refresh(database, settings, board_id, feed(greenhouse_job(1)))
    await expect(card).to_contain_text("1 open job, none in your countries.")
    await refused(database, settings, board_id)
    await expect(card).to_contain_text("There is no list of jobs at this link.")

    await tab_to(page, card.locator("summary"))
    await page.keyboard.press("Enter")
    await tab_to(page, card.get_by_role("button", name="Yes, remove it"))
    await page.keyboard.press("Enter")
    await expect(page.get_by_text("its jobs have left your list")).to_be_visible()
    await expect(page.get_by_text("You have not added a company yet.")).to_be_visible()
    await page.close()


async def test_news_leaves_a_half_written_link_and_an_open_question_alone(
    chromium: Browser, app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    page = await open_signed_in(chromium, app, PATH)
    await page.get_by_label("Link to its list of jobs").fill(LINK)
    await page.get_by_label("Name of the company").fill(NAME)
    await press(page, "Add company")
    card = page.locator("li.fact")
    await card.locator("summary").click()
    link = page.get_by_label("Link to its list of jobs")
    await link.press_sequentially("https://jobs.lev")

    [board_id] = await board_ids(database)
    await refresh(database, settings, board_id, feed())
    await expect(card).to_contain_text("No open jobs right now.")

    await expect(link).to_have_value("https://jobs.lev")
    await expect(link).to_be_focused()
    await expect(card.get_by_role("button", name="Yes, remove it")).to_be_visible()
    await page.close()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_wrong_link_is_told_where_it_belongs(
    chromium: Browser, app: RunningApp, account: UUID, scripts: bool
) -> None:
    page = await open_signed_in(chromium, app, PATH, scripts=scripts)
    link = page.get_by_label("Link to its list of jobs")
    await link.fill("https://orchard.example.com/jobs")
    await page.get_by_label("Name of the company").fill(NAME)
    await press(page, "Add company")

    await expect(page.get_by_text("Jobs can be read only from").first).to_be_visible()
    await expect(link).to_have_value("https://orchard.example.com/jobs")
    await link.fill(LINK)
    await press(page, "Add company")
    await expect(page.get_by_text("The company is added.")).to_be_visible()
    await page.close()


async def test_the_page_fits_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    page = await open_signed_in(chromium, app, PATH)
    await page.get_by_label("Link to its list of jobs").fill(LINK)
    await page.get_by_label("Name of the company").fill("W" * 100)
    await press(page, "Add company")
    [board_id] = await board_ids(database)
    await refused(database, settings, board_id)
    await expect(page.get_by_text("There is no list of jobs at this link.")).to_be_visible()
    for summary in await page.locator("main summary").all():
        await summary.click()
    for text_size in ("100%", "200%"):
        for width in (320, 768, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
            assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
    await page.close()
