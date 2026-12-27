import re

import pytest
from playwright.async_api import Page, async_playwright, expect

from applywell.db.connection import Database
from applywell.services.profile import read_facts_including_unconfirmed
from tests.db.test_resume_facts import read
from tests.services.checked_resumes import checked, employment, link, position, skill, study
from tests.services.checked_resumes import named as listed
from tests.web.conftest import RunningApp
from tests.web.resume_uploads import account_of
from tests.web.test_check_browser import (
    PATH,
    SMALL_TARGETS,
    fact,
    open_signed_in,
    tab_to,
)
from tests.web.test_fields_browser import SIDEWAYS

RESUME = checked(
    experience=(
        employment(
            "Orchard Works",
            position("Head Gardener", start=2020, highlights=("Pruned the orchard",)),
        ),
    ),
    education=(study(degree="BSc"),),
    skills=(skill("Pruning"),),
    certifications=(listed("First Aid"),),
    languages=(listed("Hindi"),),
    links=(link("https://example.com/asha"),),
)
CHANGES = (
    ("Head Gardener", "Job title", "माली प्रमुख", "माली प्रमुख"),
    ("BSc", "Degree", "مهندس زراعي", "مهندس زراعي"),
    ("Pruning", "Name", "<i>Espalier</i>", "<i>Espalier</i>"),
    ("First Aid", "Name", "First Aid at Work", "First Aid at Work"),
    ("Hindi", "Name", "Marathi", "Marathi"),
    ("https://example.com/asha", "Web address", "example.org/asha", "https://example.org/asha"),
)


async def a_read_resume(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    await read(database, await account_of(app), RESUME)


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_person_corrects_each_kind_of_fact_by_keyboard(
    app: RunningApp, database: Database, scripts: bool
) -> None:
    await a_read_resume(app, database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH, scripts=scripts)

        for title, label, typed, shown in CHANGES:
            await tab_to(page, fact(page, title).get_by_role("link", name="Correct"))
            await page.keyboard.press("Enter")
            box = page.get_by_label(label)
            await tab_to(page, box)
            await page.keyboard.press("ControlOrMeta+a")
            await page.keyboard.insert_text(typed)
            await tab_to(page, page.get_by_role("button", name="Save"))
            await page.keyboard.press("Enter")

            said = page.locator("#said")
            await expect(said).to_contain_text("Saved and confirmed")
            await expect(said).to_be_focused()
            await expect(fact(page, shown).locator(".fact__state")).to_have_text("Confirmed")
            await expect(page.get_by_text("From your resume")).to_have_count(
                6 - [change[0] for change in CHANGES].index(title) - 1
            )

        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        facts = await read_facts_including_unconfirmed(await account_of(app), database=database)
        career = [item for item in facts if item.value.kind in ("job", "education", "skill")]
        assert [item.source for item in career] == ["user"] * 3
        await chromium.close()


async def refused_job(page: Page) -> None:
    await fact(page, "Head Gardener").get_by_role("link", name="Correct").click()
    await page.get_by_label("Job title").fill("")
    await page.get_by_label("Employer").fill("")
    ended = page.get_by_role("group", name="Ended")
    await ended.get_by_label("Month").select_option(label="March")
    await page.get_by_role("button", name="Save").click()


async def test_errors_are_at_their_fields_and_cancel_saves_nothing(
    app: RunningApp, database: Database
) -> None:
    await a_read_resume(app, database)
    account_id = await account_of(app)
    before = await read_facts_including_unconfirmed(account_id, database=database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)

        await refused_job(page)
        summary = page.locator("#error-summary")
        await expect(summary).to_be_focused()
        await expect(summary).to_contain_text("2 things to correct")
        await summary.get_by_role("link", name="Enter the end year").click()
        year = page.get_by_role("group", name="Ended").get_by_label("Year")
        await expect(year).to_be_focused()
        await expect(year).to_have_attribute("aria-invalid", "true")

        await page.get_by_role("link", name="Cancel").click()
        await expect(page).to_have_url(re.compile(f"{PATH}#fact-"))
        await expect(fact(page, "Head Gardener")).to_be_in_viewport()
        assert await read_facts_including_unconfirmed(account_id, database=database) == before
        await chromium.close()


async def test_back_after_saving_and_saving_again_keeps_one_fact(
    app: RunningApp, database: Database
) -> None:
    await a_read_resume(app, database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH, scripts=False)
        await fact(page, "Pruning").get_by_role("link", name="Correct").click()
        await page.get_by_label("Name").fill("Espalier")
        await page.get_by_role("button", name="Save").dblclick()
        await expect(page.locator("#said")).to_contain_text("Saved and confirmed Espalier.")

        await page.go_back()
        if await page.get_by_role("button", name="Save").count():
            await page.get_by_role("button", name="Save").click()
            await expect(page.locator("#said")).to_contain_text("Saved and confirmed Espalier.")
        await page.goto(f"{app.url}{PATH}")
        await expect(page.locator(".fact__title").get_by_text("Espalier")).to_have_count(1)
        await expect(page.locator(".fact__title").get_by_text("Pruning")).to_have_count(0)
        await chromium.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
async def test_the_form_fits_a_narrow_screen(
    app: RunningApp, database: Database, scheme: str
) -> None:
    await app.complete_setup()
    await read(
        database,
        await account_of(app),
        checked(
            experience=(
                employment(
                    "Unbroken" * 20,
                    position("Unbroken" * 20, highlights=tuple("Unbroken" * 30 for _ in range(40))),
                ),
            )
        ),
    )
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
        await page.set_viewport_size({"width": 320, "height": 700})
        await page.get_by_role("link", name="Correct").click()
        await page.get_by_role("button", name="Save").scroll_into_view_if_needed()
        assert await page.evaluate(SIDEWAYS) <= 0
        assert await page.evaluate(SMALL_TARGETS) == []
        await chromium.close()
