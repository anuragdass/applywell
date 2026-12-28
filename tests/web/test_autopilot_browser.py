from uuid import UUID

import pytest
from playwright.async_api import Browser, expect

from applywell.db.connection import Database
from tests.web.conftest import RunningApp
from tests.web.test_autopilot import PATH, account, earn, saved
from tests.web.test_check_browser import SMALL_TARGETS, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press

__all__ = ["account"]


async def test_it_is_turned_on_with_the_keyboard_and_off_again(
    chromium: Browser, app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account)
    page = await open_signed_in(chromium, app, PATH)
    await tab_to(page, page.get_by_label("Most applications in a day"))
    await page.keyboard.press("3")
    await tab_to(page, page.locator("#may_miss"))
    await page.keyboard.press("Space")
    await tab_to(page, page.get_by_label("Applications may be sent without me"))
    await page.keyboard.press("Space")
    await page.keyboard.press("Enter")

    await expect(page.get_by_text("Autopilot is on. Applications that already")).to_be_visible()
    found = await saved(database, account)
    assert found is not None
    assert (found.turned_on, found.per_day, found.may_miss) == (True, 3, 0)

    await press(page, "Turn off autopilot")
    await expect(page.get_by_text("What it had not sent yet waits")).to_be_visible()
    await page.close()


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_missing_choice_is_told_where_it_belongs(
    chromium: Browser, app: RunningApp, database: Database, account: UUID, scripts: bool
) -> None:
    await earn(database, account)
    page = await open_signed_in(chromium, app, PATH, scripts=scripts)
    await page.get_by_label("Most applications in a day").select_option("5")
    await press(page, "Turn on autopilot")

    summary = page.locator("#error-summary")
    await expect(summary).to_be_focused()
    await summary.get_by_role("link", name="Choose how well a job has to fit.").click()
    await expect(page.locator("#may_miss")).to_be_focused()
    await expect(page.get_by_label("Most applications in a day")).to_have_value("5")
    await page.close()


async def test_the_page_fits_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database, account: UUID
) -> None:
    await earn(database, account)
    page = await open_signed_in(chromium, app, PATH)
    await press(page, "Turn on autopilot")
    for text_size in ("100%", "200%"):
        for width in (320, 768, 1440):
            await page.set_viewport_size({"width": width, "height": 900})
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
            assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
    await page.close()
