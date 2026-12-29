import pytest
from playwright.async_api import Browser, expect

from applywell.db.connection import Database
from tests.services.requirement_fit.asking import Asks
from tests.web.conftest import RunningApp
from tests.web.test_check_browser import (
    OVERLAPPING_TARGETS,
    SMALL_TARGETS,
    open_signed_in,
    tab_to,
)
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press
from tests.web.test_skills import DOCKER, PATH, account, read_jobs, work_id

__all__ = ["account", "work_id"]

LONG = Asks("skill", ("Greenhouse" * 8,), says="Whateverisasked" * 19)


@pytest.mark.usefixtures("account")
async def test_a_skill_is_planned_and_undone_in_place_with_the_keyboard(
    chromium: Browser, app: RunningApp, database: Database
) -> None:
    welding = Asks("skill", ("Welding",))
    await read_jobs(database, (DOCKER, welding), (DOCKER, welding))
    page = await open_signed_in(chromium, app, PATH)
    card = page.get_by_role("listitem").filter(has=page.get_by_role("heading", name="Docker"))
    await tab_to(page, card.get_by_role("button", name="I want to learn this Docker"))
    await page.keyboard.press("Enter")

    undo = card.get_by_role("button", name="Take it off the list for Docker")
    await expect(card.get_by_text("On your list to learn")).to_be_visible()
    await expect(undo).to_be_focused()
    await page.wait_for_timeout(800)
    await page.keyboard.press("Enter")

    await expect(card.get_by_role("button", name="I want to learn this Docker")).to_be_focused()
    await expect(page.get_by_role("heading", name="Welding")).to_be_visible()
    await page.close()


@pytest.mark.usefixtures("work_id")
@pytest.mark.parametrize("scripts", [True, False])
async def test_a_skill_that_jobs_ask_for_is_added_with_its_job(
    chromium: Browser, app: RunningApp, database: Database, scripts: bool
) -> None:
    await read_jobs(database, (DOCKER,), (DOCKER,))
    page = await open_signed_in(chromium, app, PATH, scripts=scripts)
    await page.get_by_role("link", name="I already have this Docker").click()
    await page.get_by_label("Where did you use it?").select_option("Gardener at Orchard Works")
    await press(page, "Save")

    summary = page.locator("#error-summary")
    await expect(summary).to_be_focused()
    await summary.get_by_role("link").click()
    await page.keyboard.type("Ran the greenhouse in Docker.")
    await press(page, "Save")

    await expect(page.get_by_text("The skill is in your profile.")).to_be_visible()
    await expect(page.get_by_text("Nothing to add right now")).to_be_visible()
    await page.close()


@pytest.mark.usefixtures("work_id")
async def test_the_pages_fit_every_width_also_with_text_twice_as_large(
    chromium: Browser, app: RunningApp, database: Database
) -> None:
    await read_jobs(database, (DOCKER, LONG), (DOCKER, LONG))
    page = await open_signed_in(chromium, app, PATH)
    for path in (PATH, f"{PATH}/add?name=Docker"):
        await page.goto(f"{app.url}{path}")
        assert await page.evaluate(OVERLAPPING_TARGETS) == [], path
        await page.evaluate("document.querySelectorAll('details').forEach(it => it.open = true)")
        for text_size in ("100%", "200%"):
            for width in (320, 768, 1440):
                await page.set_viewport_size({"width": width, "height": 900})
                await page.evaluate(
                    "size => document.documentElement.style.fontSize = size", text_size
                )
                assert await page.evaluate(SIDEWAYS) == 0, (path, text_size, width)
                assert await page.evaluate(SMALL_TARGETS) == [], (path, text_size, width)
    await page.close()
