import asyncio
import json
from uuid import UUID

import pytest
from playwright.async_api import (
    Locator,
    Page,
    Request,
    Route,
    ViewportSize,
    async_playwright,
    expect,
)

from applywell.db.connection import Database
from applywell.schemas.profile import Basics, Markets, WorkEligibility
from applywell.services.profile import (
    read_confirmed_facts,
    read_work_eligibility_questions,
    save_basics,
    save_user_fact,
)
from applywell.web.routes import setup
from tests.conftest import eventually
from tests.web.conftest import EMAIL, PASSWORD, RunningApp
from tests.web.test_browser import fill_access_form, fill_basics, reported_presses

PHONE_SCREEN = ViewportSize(width=320, height=640)
SIDEWAYS_OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
FOCUSED = "document.activeElement.id"


async def assert_no_sideways_scroll(page: Page) -> None:
    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0


def work_question(page: Page, country: str, question: str) -> Locator:
    in_place = "the United States" if country == "United States" else country
    text = {
        "authorized": f"Are you legally allowed to work in {in_place} now?",
        "sponsorship": f"Will you need visa sponsorship in {in_place}, now or in the future?",
    }[question]
    return page.get_by_role("radiogroup", name=text, exact=True)


async def answer_work_questions(
    page: Page, country: str, *, authorized: str, sponsorship: str
) -> None:
    for question, choice in (("authorized", authorized), ("sponsorship", sponsorship)):
        await work_question(page, country, question).get_by_label(choice, exact=True).check()


async def skip_the_resume(page: Page, app: RunningApp) -> None:
    await expect(page).to_have_url(f"{app.url}/setup/resume")
    await page.get_by_role("button", name="Skip for now").click()


async def skip_job_preferences(page: Page, app: RunningApp) -> None:
    await expect(page).to_have_url(f"{app.url}/setup/job-preferences")
    await page.get_by_role("button", name="Skip for now").press("Enter")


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

        await skip_the_resume(page, app)
        await expect(page).to_have_url(f"{app.url}/setup/work-eligibility")
        await assert_no_sideways_scroll(page)
        await answer_work_questions(page, "India", authorized="Yes", sponsorship="No")
        await page.get_by_role("button", name="Save and continue").click()
        await skip_job_preferences(page, app)

        await expect(page).to_have_url(f"{app.url}/")
        await expect(page.get_by_role("link", name="Add your details")).to_be_hidden()
        await page.get_by_role("link", name="Settings").click()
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


async def type_and_move_on(page: Page, text: str) -> None:
    await page.keyboard.type(text)
    await page.keyboard.press("Tab")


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
        await expect(summary).to_contain_text("Nothing from this page has been saved.")
        await expect(page.get_by_label("City you live in")).to_have_value("नाशिक")
        await assert_no_sideways_scroll(page)

        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        await expect(page.get_by_label("Full name")).to_be_focused()
        await type_and_move_on(page, "आशा शर्मा")
        await type_and_move_on(page, "India")
        await expect(page.get_by_label("Country code")).to_have_value("")
        await page.keyboard.press("Tab")
        await expect(page.get_by_label("State or region")).to_be_focused()
        await type_and_move_on(page, "महाराष्ट्र")
        await type_and_move_on(page, "India")
        await type_and_move_on(page, "98765 43210")
        await page.keyboard.press("Space")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")

        await expect(page).to_have_url(f"{app.url}/setup/resume")
        await assert_no_sideways_scroll(page)
        await page.get_by_role("button", name="Skip for now").press("Enter")
        await expect(page).to_have_url(f"{app.url}/setup/work-eligibility")
        await page.get_by_role("button", name="Save and continue").press("Enter")
        await expect(page.get_by_role("group", name="2 things to correct")).to_be_focused()
        await assert_no_sideways_scroll(page)
        await page.keyboard.press("Tab")
        await page.keyboard.press("Enter")
        first_question = page.get_by_role("radiogroup").first
        await expect(first_question.get_by_label("Yes")).to_be_focused()
        await page.keyboard.press("Space")
        await page.keyboard.press("Tab")
        await page.keyboard.press("Space")
        await page.keyboard.press("Tab")
        await expect(page.get_by_role("button", name="Save and continue")).to_be_focused()
        await page.keyboard.press("Enter")

        await skip_job_preferences(page, app)
        await expect(page).to_have_url(f"{app.url}/")
        await chromium.close()


async def sign_up_to_basics(page: Page, app: RunningApp) -> None:
    await page.goto(f"{app.url}/signup")
    await fill_access_form(page)
    await page.get_by_role("button", name="Create account").click()
    await expect(page).to_have_url(f"{app.url}/setup/basics")


async def test_a_skipped_step_does_not_come_back_after_signing_in_again(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await sign_up_to_basics(page, app)
        await fill_basics(page)
        await page.get_by_label("United States", exact=True).check()
        await page.get_by_role("button", name="Save and continue").click()
        await skip_the_resume(page, app)
        await expect(page.get_by_role("radiogroup")).to_have_count(4)
        await assert_no_sideways_scroll(page)

        await page.get_by_role("button", name="Skip for now").click()
        await skip_job_preferences(page, app)

        await expect(page).to_have_url(f"{app.url}/")
        await page.get_by_role("link", name="Settings").click()
        await page.get_by_role("button", name="Sign out").click()
        await page.get_by_label("Email address").fill(EMAIL)
        await page.get_by_label("Password", exact=True).fill(PASSWORD)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{app.url}/")
        await page.get_by_role("link", name="Answer now").click()
        await expect(page).to_have_url(f"{app.url}/profile/work-eligibility")
        await expect(page.get_by_role("radiogroup")).to_have_count(4)
        await chromium.close()


async def test_each_question_stores_the_answer_given_to_it(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await sign_up_to_basics(page, app)
        await fill_basics(page)
        await page.get_by_label("United States", exact=True).check()
        await page.get_by_role("button", name="Save and continue").click()
        await skip_the_resume(page, app)

        await answer_work_questions(page, "India", authorized="Yes", sponsorship="No")
        await answer_work_questions(page, "United States", authorized="No", sponsorship="Yes")
        await page.get_by_role("button", name="Save and continue").click()
        await skip_job_preferences(page, app)
        await expect(page).to_have_url(f"{app.url}/")
        await chromium.close()

    account_id = await app.create_account()
    facts = await read_confirmed_facts(account_id, database=app.context.database)
    stored = {
        fact.value.kind: (fact.value.authorized, fact.value.needs_sponsorship)
        for fact in facts
        if isinstance(fact.value, WorkEligibility)
    }
    assert stored == {
        "work_eligibility_india": (True, False),
        "work_eligibility_us": (False, True),
    }


@pytest.mark.parametrize("scripts", [True, False])
async def test_a_choice_made_by_accident_is_undone_without_losing_the_other_country(
    app: RunningApp, scripts: bool
) -> None:
    await app.complete_setup()
    account_id = await app.create_account()
    both = Markets(markets=frozenset({"india", "us"}))
    await save_user_fact(account_id, both, database=app.context.database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN, java_script_enabled=scripts)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{app.url}/setup/work-eligibility")

        await answer_work_questions(page, "United States", authorized="Yes", sponsorship="No")
        authorized = work_question(page, "India", "authorized")
        later = page.get_by_role("group", name="India", exact=True).get_by_role("checkbox")
        await expect(later).to_be_checked()
        await authorized.get_by_label("Yes", exact=True).check()
        if scripts:
            await expect(later).not_to_be_checked()
        await later.check()
        if scripts:
            await expect(authorized.get_by_label("Yes", exact=True)).not_to_be_checked()
        await page.get_by_role("button", name="Save and continue").click()
        if not scripts:
            await expect(page.get_by_role("group", name="1 thing to correct")).to_be_focused()
            await expect(authorized.get_by_label("Yes", exact=True)).to_be_checked()
            await expect(later).to_have_accessible_name(
                "Answer the India questions later and remove the answers above"
            )
            await page.get_by_role("button", name="Save and continue").click()

        await expect(page).to_have_url(f"{app.url}/")
        await chromium.close()

    questions = await read_work_eligibility_questions(account_id, database=app.context.database)
    assert questions.answers == (
        WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False),
    )
    assert questions.skipped == {"india"}


async def test_choosing_later_or_an_answer_takes_back_the_other_and_its_errors(
    app: RunningApp,
) -> None:
    await app.complete_basics()
    await app.skip_resume()
    account_id = await app.create_account()
    both = Markets(markets=frozenset({"india", "us"}))
    await save_user_fact(account_id, both, database=app.context.database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await page.goto(f"{app.url}/login")
        await fill_access_form(page)
        await page.get_by_role("button", name="Sign in").click()
        await expect(page).to_have_url(f"{app.url}/setup/work-eligibility")
        await page.get_by_role("button", name="Save and continue").click()
        await expect(page.locator(".field__error")).to_have_count(4)
        later = page.get_by_label("Answer the India questions later")
        authorized = work_question(page, "India", "authorized")

        await later.check()
        await expect(
            page.locator("#india_authorized-error, #india_sponsorship-error")
        ).to_have_count(0)
        await expect(page.get_by_role("group", name="2 things left to correct")).to_be_visible()
        await authorized.get_by_label("No", exact=True).check()

        await expect(later).not_to_be_checked()
        await expect(authorized.get_by_label("No", exact=True)).to_be_checked()
        await chromium.close()


async def test_yes_and_no_share_a_line_until_large_text_needs_the_room(app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page(viewport=PHONE_SCREEN)
        await sign_up_to_basics(page, app)
        await fill_basics(page)
        await page.get_by_role("button", name="Save and continue").click()
        await skip_the_resume(page, app)
        choices = page.get_by_role("radiogroup").first.locator(".choice")

        for text_size, lines in (("100%", 1), ("200%", 2)):
            await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
            boxes = [await choice.bounding_box() for choice in await choices.all()]
            assert len({box["y"] for box in boxes if box}) == lines
            assert all(box and box["height"] >= 44 for box in boxes)
            await assert_no_sideways_scroll(page)
        await chromium.close()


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
        await expect(page).to_have_url(f"{app.url}/setup/resume")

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

        await expect(page).to_have_url(f"{app.url}/setup/resume")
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
