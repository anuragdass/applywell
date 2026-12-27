import pytest
from playwright.async_api import Page, async_playwright, expect

from applywell.db.connection import Database
from applywell.services.profile import read_confirmed_facts
from tests.web.conftest import RunningApp
from tests.web.resume_uploads import account_of
from tests.web.test_check_browser import PATH, SMALL_TARGETS, fact, open_signed_in, tab_to
from tests.web.test_fields_browser import SIDEWAYS

ADDITIONS = (
    ("job", (("Job title", "माली प्रमुख"),), "माली प्रमुख"),
    ("education", (("Degree", "BSc"),), "BSc"),
    ("skill", (("Skills", "Pruning, Grafting"),), "Grafting"),
    ("certification", (("Courses and certificates", "First Aid"),), "First Aid"),
    ("language", (("Languages", "مدير"),), "مدير"),
    ("link", (("Web address", "example.org/asha"),), "https://example.org/asha"),
)


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_person_without_a_resume_adds_each_kind_by_keyboard(
    app: RunningApp, database: Database, scripts: bool
) -> None:
    await app.complete_setup()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH, scripts=scripts)

        for kind, fields, shown in ADDITIONS:
            await tab_to(page, page.locator(f"#add-{kind}"))
            await page.keyboard.press("Enter")
            if kind == "link":
                await tab_to(page, page.get_by_label("Kind of link"))
                await page.keyboard.press("g")
            for label, typed in fields:
                await tab_to(page, page.get_by_label(label))
                await page.keyboard.insert_text(typed)
            await tab_to(page, page.get_by_role("button", name="Save"))
            await page.keyboard.press("Enter")

            said = page.locator("#said")
            await expect(said).to_contain_text("Added and confirmed")
            await expect(said).to_be_focused()
            await expect(fact(page, shown).locator(".fact__state")).to_have_text("Confirmed")

        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        facts = await read_confirmed_facts(await account_of(app), database=database)
        added = [item for item in facts if item.value.kind in {kind for kind, *_ in ADDITIONS}]
        assert [item.source for item in added] == ["user"] * 7
        await chromium.close()


async def refused_skills(page: Page) -> None:
    await page.locator("#add-skill").click()
    await page.get_by_label("Skills").fill(f"Pruning\n{'Unbroken' * 40}")
    await page.get_by_role("button", name="Save").click()
    await expect(page.locator("#error-summary")).to_be_focused()


async def test_the_pages_that_add_fit_a_narrow_screen(app: RunningApp) -> None:
    await app.complete_setup()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await page.set_viewport_size({"width": 320, "height": 700})
        assert not await page.evaluate(SIDEWAYS)
        assert await page.evaluate(SMALL_TARGETS) == []

        await refused_skills(page)

        assert not await page.evaluate(SIDEWAYS)
        assert await page.evaluate(SMALL_TARGETS) == []
        await chromium.close()
