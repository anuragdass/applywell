import asyncio
import json
from uuid import UUID

import pytest
from playwright.async_api import (
    Page,
    Request,
    Route,
    ViewportSize,
    async_playwright,
    expect,
)

from applywell.db.connection import Database
from applywell.schemas.profile import Basics
from applywell.services.profile import read_confirmed_facts, save_basics
from applywell.web.routes import setup
from tests.conftest import eventually
from tests.web.conftest import EMAIL, PASSWORD, RunningApp
from tests.web.test_browser import fill_access_form, fill_basics, reported_presses

PHONE_SCREEN = ViewportSize(width=320, height=640)
SIDEWAYS_OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
FOCUSED = "document.activeElement.id"


async def assert_no_sideways_scroll(page: Page) -> None:
    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0


async def test_a_new_person_sets_up_on_a_narrow_phone_and_finds_it_saved(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await page.goto(f"{app.url}/signup")
        await fill_access_form(page)
        await page.get_by_role("button", name="Create account").click()

        await expect(page).to_have_url(f"{app.url}/setup/basics")
        await assert_no_sideways_scroll(page)
        await fill_basics(page)
        await page.get_by_role("button", name="Save and continue").click()

        await expect(page).to_have_url(f"{app.url}/")
        await expect(page.get_by_role("link", name="Add your details")).to_be_hidden()
        await page.get_by_role("button", name="Sign out").click()
        await page.get_by_label("Email address").fill(EMAIL)
        await page.get_by_label("Password", exact=True).fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{app.url}/")
        await page.goto(f"{app.url}/setup/basics")
        await expect(page.get_by_label("Full name")).to_have_value("Asha Testwell")
        await expect(page.get_by_label("Country code")).to_have_value("IN")
        await expect(page.get_by_label("Phone number")).to_have_value("098765 43210")
        await expect(page.get_by_label("India", exact=True)).to_be_checked()
        await chromium.close()


async def test_without_javascript_and_by_keyboard_mistakes_are_shown_and_corrected(
    app: RunningApp,
) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN, java_script_enabled=False)
        await page.goto(f"{app.url}/signup")
        await fill_access_form(page)
        await page.get_by_role("button", name="Create account").press("Enter")

        await page.get_by_label("City you live in").fill("नाशिक")
        await page.get_by_role("button", name="Save and continue").press("Enter")

        summary = page.get_by_role("group", name="5 things to correct")
        await expect(summary).to_be_focused()
        await expect(summary).to_contain_text("Nothing has been saved yet.")
        await expect(page.get_by_label("City you live in")).to_have_value("नाशिक")
        await assert_no_sideways_scroll(page)

        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await expect(page.get_by_label("Full name")).to_be_focused()
        await page.keyboard.type("आशा शर्मा")
        await page.keyboard.press("Tab")
        await page.keyboard.type("India")
        await page.keyboard.press("Tab")
        await expect(page.get_by_label("Country code")).to_have_value("")
        await page.keyboard.press("Tab")
        await page.keyboard.type("India")
        await page.keyboard.press("Tab")
        await page.keyboard.type("98765 43210")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Space")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")

        await expect(page.get_by_role("heading", name="Overview")).to_be_visible()
        await chromium.close()


async def sign_up_to_basics(page: Page, app: RunningApp) -> None:
    await page.goto(f"{app.url}/signup")
    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").click()
    await expect(page).to_have_url(f"{app.url}/setup/basics")


async def test_the_code_follows_the_country_until_the_person_chooses_one(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await sign_up_to_basics(page, app)
        country = page.get_by_label("Country you live in")
        code = page.get_by_label("Country code")
        await expect(code).to_have_value("")

        await country.select_option("IN")
        await expect(code).to_have_value("IN")
        await country.select_option("US")
        await expect(code).to_have_value("US")
        await country.select_option("AQ")
        await expect(code).to_have_value("")
        await code.select_option("IN")
        await country.select_option("US")

        await expect(code).to_have_value("IN")
        await fill_basics(page)
        await page.get_by_label("Phone number").fill("90123 45678")
        await page.get_by_role("button", name="Save and continue").click()
        await expect(page).to_have_url(f"{app.url}/")

        await page.goto(f"{app.url}/setup/basics")
        await country.select_option("US")
        await expect(code).to_have_value("IN")
        await expect(page.get_by_label("Phone number")).to_have_value("090123 45678")
        await chromium.close()


async def test_a_double_press_on_save_sends_the_form_once(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = asyncio.Event()
    posted: list[str] = []

    async def held(account_id: UUID, basics: Basics, *, database: Database) -> None:
        await release.wait()
        await save_basics(account_id, basics, database=database)

    def record(request: Request) -> None:
        if request.method == "POST" and request.url.endswith("/setup/basics"):
            posted.append(request.url)

    async def sent() -> bool:
        return bool(posted)

    async def both_reported() -> bool:
        return len(presses) == 2

    monkeypatch.setattr(setup, "save_basics", held)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        presses = await reported_presses(page)
        await sign_up_to_basics(page, app)
        presses.clear()
        await fill_basics(page)
        page.on("request", record)
        box = await page.get_by_role("button", name="Save and continue").bounding_box()
        assert box
        middle = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        try:
            await page.mouse.click(*middle)
            await eventually(sent, 5)
            await page.mouse.click(*middle)
            await eventually(both_reported, 5)
            await page.wait_for_timeout(500)
        finally:
            release.set()

        await expect(page).to_have_url(f"{app.url}/")
        await chromium.close()

    account_id = await app.create_account()
    assert len(posted) == 1
    busy = ["visible", "Saving", "true", "Saving"]
    assert [json.loads(press) for press in presses] == [[False, *busy], [True, *busy]]
    assert len(await read_confirmed_facts(account_id, database=database)) == 4


async def test_a_country_chosen_before_the_script_arrives_still_fills_the_code(
    app: RunningApp,
) -> None:
    arrive = asyncio.Event()

    async def late(route: Route) -> None:
        await arrive.wait()
        await route.continue_()

    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        await sign_up_to_basics(page, app)
        await page.route("**/follow.js", late)
        await page.reload(wait_until="commit")
        country = page.get_by_label("Country you live in")
        code = page.get_by_label("Country code")

        await country.select_option("IN")
        await expect(code).to_have_value("")
        arrive.set()

        await expect(code).to_have_value("IN")
        await country.select_option("US")
        await expect(code).to_have_value("US")
        await chromium.close()


async def test_the_script_leaves_what_the_server_sent_and_follows_what_the_browser_restores(
    app: RunningApp,
) -> None:
    restore = """([country, code]) => {
      document.getElementById("country").value = country;
      document.getElementById("phone_code").value = code;
      window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
    }"""
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        await sign_up_to_basics(page, app)
        code = page.get_by_label("Country code")

        await page.evaluate(restore, ["IN", ""])
        await expect(code).to_have_value("IN")
        await page.evaluate(restore, ["IN", "GB"])
        await expect(code).to_have_value("GB")

        await page.goto(f"{app.url}/setup/basics")
        await page.get_by_label("Country you live in").select_option("IN")
        await code.select_option("")
        await page.get_by_role("button", name="Save and continue").click()
        await expect(page.get_by_role("group", name="to correct")).to_be_visible()

        await expect(page.get_by_label("Country you live in")).to_have_value("IN")
        await expect(code).to_have_value("")
        await chromium.close()
