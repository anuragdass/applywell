from uuid import UUID

import pytest
from playwright.async_api import Page, async_playwright, expect

from applywell.db.connection import Database
from applywell.db.events import latest_event_id
from applywell.schemas.career import Skill
from applywell.schemas.profile import ProposedFact
from applywell.services.career_facts import confirm_certain_facts, read_career_facts
from applywell.services.profile import add_facts, confirm_fact, remove_fact, save_user_fact
from applywell.web.check_wording import ADD_YOUR_FACTS, CHECK_WHAT_WAS_READ, YOUR_FACTS
from tests.db.test_resume_facts import read, reset_to_unread, upload
from tests.proposed_facts import propose_facts
from tests.services.checked_resumes import checked, skill
from tests.web.conftest import BASICS, RunningApp
from tests.web.markup import element, elements
from tests.web.resume_uploads import account_of
from tests.web.test_check_browser import (
    PATH,
    SMALL_TARGETS,
    fact,
    open_signed_in,
    tab_to,
)
from tests.web.test_fields_browser import SIDEWAYS

RESUME_STEP = "/setup/resume"
SCREENS = ("/", RESUME_STEP)
HEARING_NEWS = {"/": "#overview-profile", RESUME_STEP: "#resume-news"}
RESUME = checked(skills=(skill("Pruning"), skill("Grafting")))


async def ways_to_the_facts(app: RunningApp) -> dict[str, list[str]]:
    """The classes of every link to the page, on each screen that leads to it."""
    async with app.signed_in_client() as (client, _):
        return {
            screen: [
                item.attributes.get("class") or ""
                for item in elements((await client.get(screen)).text)
                if item.tag == "a" and item.attributes.get("href") == PATH
            ]
            for screen in SCREENS
        }


async def words_of(app: RunningApp, screen: str) -> str:
    async with app.signed_in_client() as (client, _):
        return (await client.get(screen)).text


async def test_before_the_basics_there_is_no_way_to_the_facts(app: RunningApp) -> None:
    await app.create_account()

    assert await ways_to_the_facts(app) == {"/": [], RESUME_STEP: []}
    # The stylesheet hides this box only while it holds nothing, not even a space.
    assert 'hx-disinherit="hx-sync"></div>' in await words_of(app, "/")


async def test_an_empty_profile_is_offered_to_be_filled_by_hand(app: RunningApp) -> None:
    await app.complete_setup()

    for screen, classes in (await ways_to_the_facts(app)).items():
        [link] = classes
        assert "button--primary" not in link
        assert ADD_YOUR_FACTS in await words_of(app, screen)


async def test_with_nothing_waiting_the_way_is_quiet(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    await add_facts(await account_of(app), [Skill(name="Pruning")], since=None, database=database)

    for screen, classes in (await ways_to_the_facts(app)).items():
        [link] = classes
        assert "button--primary" not in link
        page = await words_of(app, screen)
        assert YOUR_FACTS in page
        assert CHECK_WHAT_WAS_READ not in page
    async with app.signed_in_client() as (client, _):
        resume_step = (await client.get(RESUME_STEP)).text
    assert element(resume_step, "resume-profile-link")


async def test_while_something_waits_each_screen_says_to_check_it(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await read(database, await account_of(app), RESUME)

    ways = await ways_to_the_facts(app)

    assert ways["/"] == ["link link--standalone"]
    assert ways[RESUME_STEP] == ["button button--primary"]
    for screen in SCREENS:
        assert CHECK_WHAT_WAS_READ in await words_of(app, screen)


async def test_a_resume_that_is_not_read_leaves_the_way_quiet(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await upload(database, await account_of(app))

    ways = await ways_to_the_facts(app)

    assert ways[RESUME_STEP] == ["button button--quiet"]


async def test_the_page_is_named_for_what_it_is_for(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    empty = await words_of(app, PATH)
    await read(database, await account_of(app), RESUME)
    waiting = await words_of(app, PATH)

    for page, title in ((empty, YOUR_FACTS), (waiting, CHECK_WHAT_WAS_READ)):
        assert f"<title>{title} · " in page
        assert f"<h1>{title}</h1>" in page


async def test_each_change_by_the_person_is_an_event(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, RESUME)

    async def latest() -> int:
        async with database.unit_of_work() as session:
            return await latest_event_id(session, account_id)

    async def waiting() -> list[UUID]:
        facts = await read_career_facts(account_id, database=database)
        return list(facts.certain_ids)

    seen = [await latest()]
    first, second = await waiting()
    await confirm_fact(account_id, first, database=database)
    seen.append(await latest())
    await confirm_certain_facts(account_id, [second], database=database)
    seen.append(await latest())
    await confirm_certain_facts(account_id, [second], database=database)
    assert await latest() == seen[-1]
    await add_facts(account_id, [Skill(name="Budding")], since=None, database=database)
    seen.append(await latest())
    await remove_fact(account_id, second, database=database)
    seen.append(await latest())

    assert seen == sorted(set(seen))


async def follow_to_an_added_skill(page: Page) -> None:
    await tab_to(page, page.get_by_role("link", name=ADD_YOUR_FACTS))
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_role("link", name="Add skills"))
    await page.keyboard.press("Enter")
    await tab_to(page, page.get_by_label("Skills"))
    await page.keyboard.insert_text("Pruning")
    await tab_to(page, page.get_by_role("button", name="Save"))
    await page.keyboard.press("Enter")
    await expect(page.locator("#said")).to_contain_text("Added and confirmed Pruning")


@pytest.mark.parametrize("scripts", [True, False])
@pytest.mark.parametrize("screen", SCREENS)
async def test_a_new_person_reaches_an_added_skill_by_keyboard(
    app: RunningApp, screen: str, scripts: bool
) -> None:
    await app.complete_setup()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, screen, scripts=scripts)

        await follow_to_an_added_skill(page)

        await page.goto(f"{app.url}{screen}")
        await expect(page.get_by_role("link", name=YOUR_FACTS, exact=True)).to_be_visible()
        await chromium.close()


@pytest.mark.parametrize("screen", SCREENS)
async def test_the_way_follows_what_is_done_elsewhere(
    app: RunningApp, database: Database, screen: str
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, screen)
        check = page.get_by_role("link", name=CHECK_WHAT_WAS_READ)
        quiet = page.get_by_role("link", name=YOUR_FACTS, exact=True)
        await expect(page.get_by_role("link", name=ADD_YOUR_FACTS)).to_be_visible()

        await read(database, account_id, RESUME)
        await expect(check).to_be_visible()
        facts = await read_career_facts(account_id, database=database)
        first, second = facts.certain_ids
        await confirm_fact(account_id, first, database=database)
        await remove_fact(account_id, second, database=database)

        await expect(quiet).to_be_visible()
        await expect(check).to_have_count(0)
        await remove_fact(account_id, first, database=database)
        await expect(page.get_by_role("link", name=ADD_YOUR_FACTS)).to_be_visible()
        await chromium.close()


@pytest.mark.parametrize(
    ("skills", "presses"),
    [
        (("Pruning",), ("This is right",)),
        (("Pruning",), ("Remove", "Yes, remove it")),
        (("Pruning", "Grafting"), ("Confirm all 2",)),
    ],
)
async def test_settling_the_last_one_renames_the_open_page(
    app: RunningApp, database: Database, skills: tuple[str, ...], presses: tuple[str, ...]
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    # With something left to list, a removal is answered by its own part of the page.
    await add_facts(account_id, [Skill(name="Budding")], since=None, database=database)
    await read(database, account_id, checked(skills=tuple(skill(name) for name in skills)))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await expect(page.locator("h1")).to_have_text(CHECK_WHAT_WAS_READ)

        # What was added by hand can be removed as well, so the removal is that of the one read.
        removal = presses[0] == "Remove"
        within = fact(page, "Pruning") if removal else page.locator("body")
        for press in presses:
            control = within.locator("summary, button").filter(has_text=press)
            await control.filter(visible=True).first.click()

        await expect(page.locator("h1")).to_have_text(YOUR_FACTS)
        await expect(page).to_have_title(f"{YOUR_FACTS} · Applywell")
        await chromium.close()


async def test_the_screens_that_lead_there_fit_a_narrow_screen_with_large_text(
    app: RunningApp,
) -> None:
    await app.complete_setup()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, "/")
        await page.set_viewport_size({"width": 320, "height": 700})
        for screen in (*SCREENS, PATH):
            await page.goto(f"{app.url}{screen}")
            assert await page.evaluate(SMALL_TARGETS) == []
            # Set from the script's side, which the page's security policy does not govern.
            await page.evaluate("document.documentElement.style.fontSize = '200%'")
            assert not await page.evaluate(SIDEWAYS)
        await chromium.close()


@pytest.mark.parametrize("screen", SCREENS)
async def test_the_way_follows_what_is_added_elsewhere_without_a_resume(
    app: RunningApp, database: Database, screen: str
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, screen)
        await expect(page.get_by_role("link", name=ADD_YOUR_FACTS)).to_be_visible()
        hearing = page.locator(HEARING_NEWS[screen])
        await hearing.evaluate("element => element.dataset.kept = 'yes'")

        await add_facts(account_id, [Skill(name="Pruning")], since=None, database=database)

        await expect(page.get_by_role("link", name=YOUR_FACTS, exact=True)).to_be_visible()
        await expect(page.get_by_role("link", name=ADD_YOUR_FACTS)).to_have_count(0)
        # A replaced listener misses what arrives before htmx has set up its successor.
        await expect(hearing).to_have_attribute("data-kept", "yes")
        await chromium.close()


async def test_while_the_resume_is_read_again_the_resume_step_stays_quiet(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, RESUME)
    await reset_to_unread(database)

    resume_step = await words_of(app, RESUME_STEP)

    assert CHECK_WHAT_WAS_READ not in resume_step
    assert element(resume_step, "resume-profile").attributes["class"] == "button button--quiet"
    assert CHECK_WHAT_WAS_READ in await words_of(app, "/")


async def test_basics_that_are_only_proposed_are_not_given(
    app: RunningApp, database: Database
) -> None:
    await app.create_account()
    account_id = await account_of(app)
    await save_user_fact(account_id, BASICS.markets, database=database)
    proposals = [
        ProposedFact(value=value, evidence="on the resume")
        for value in (BASICS.full_name, BASICS.residence, BASICS.phone)
    ]
    await propose_facts(account_id, proposals, database=database)

    assert await ways_to_the_facts(app) == {"/": [], RESUME_STEP: []}


async def test_what_waits_is_linked_before_the_basics_are_given(
    app: RunningApp, database: Database
) -> None:
    await app.create_account()
    await read(database, await account_of(app), RESUME)

    assert CHECK_WHAT_WAS_READ in await words_of(app, "/")
    for classes in (await ways_to_the_facts(app)).values():
        assert len(classes) == 1
