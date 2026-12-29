import asyncio
from typing import Literal

import pytest
from playwright.async_api import (
    Browser,
    FilePayload,
    Locator,
    Page,
    Route,
    ViewportSize,
    async_playwright,
    expect,
)

from applywell.db.connection import Database
from applywell.schemas.resume_facts import UnusedLines
from applywell.services.profile import read_confirmed_facts
from tests.db.test_resume_facts import claim, finish, read, upload
from tests.services.checked_resumes import checked, employment, position, skill
from tests.services.resume_facts.claims import entry, names, stated
from tests.services.resume_facts.fake_model import UseModel
from tests.services.resume_text.files import Page as PdfPage
from tests.services.resume_text.files import lines_down, pdf
from tests.web.conftest import RunningApp, after_the_quiet_moment
from tests.web.resume_uploads import account_of
from tests.web.test_browser import fill_access_form, open_streams
from tests.web.test_check_page import fail_the_reading
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_resume_browser import press
from tests.web.test_resume_live_browser import read as read_uploaded

PATH = "/profile/check"
LINES = (
    "Asha Testperson",
    "asha.testperson@example.com",
    "Gardener at Orchard Works",
    "2019 - 2022",
    "Nursery hand at Hillside Nursery",
    "2015 - 2016",
    "2017 - 2018",
    "Skills: Pruning, Grafting",
)
ANSWER: dict[str, object] = {
    "full_name": stated("Asha Testperson", 1),
    "email": stated("asha.testperson@example.com", 2),
    "experience": [
        entry(3, 4, 3, employer="Orchard Works", title="Gardener", dates="2019 - 2022"),
        entry(5, 7, 5, employer="Hillside Nursery", title="Nursery hand", dates="2015 - 2016"),
    ],
    "skills": [names(8, "Pruning", "Grafting")],
}
RESUME: FilePayload = {
    "name": "cv.pdf",
    "mimeType": "application/pdf",
    "buffer": pdf(PdfPage(lines_down(50, 780, *LINES))),
}
HINDI = "बागवानी और पौधों की देखभाल का लंबा अनुभव"
UNBROKEN = "Unbroken" * 20
CONFIRM_ALL = "#confirm-all-form button"
# Long enough for a person to press something else while the answer is on its way.
SLOW = 1.5
# Links inside a sentence are not targets of their own, and nor is the hidden skip link.
SMALL_TARGETS = """() => [...document.querySelectorAll(
    "main button, main summary, main .link--standalone, main a.button, main .link--external")]
  .filter((item) => item.checkVisibility())
  .filter((item) => item.getBoundingClientRect().height < 44)
  .map((item) => item.textContent.trim())"""
OVERLAPPING_TARGETS = """() => {
  const targets = [...document.querySelectorAll("main :is(a, button, summary)")]
    .filter((item) => item.checkVisibility())
    .map((item) => [item.textContent.trim(), item.getBoundingClientRect()]);
  return targets.flatMap(([name, one], at) => targets.slice(at + 1)
    .filter(([, two]) => one.left < two.right - 1 && two.left < one.right - 1
      && one.top < two.bottom - 1 && two.top < one.bottom - 1)
    .map(([other]) => `${name} / ${other}`));
}"""


async def open_signed_in(
    browser: Browser, app: RunningApp, path: str, *, scripts: bool = True
) -> Page:
    page = await browser.new_page(java_script_enabled=scripts)
    page.set_default_timeout(10_000)
    await page.goto(f"{app.url}{path}")
    await fill_access_form(page)
    await press(page, "Sign in")
    await page.goto(f"{app.url}{path}")
    return page


def fact(page: Page, title: str) -> Locator:
    return page.locator("li:is(.fact, .fact-row)").filter(has=page.get_by_text(title, exact=True))


def title(page: Page, name: str) -> Locator:
    return page.locator(".fact__title").get_by_text(name, exact=True)


async def shown_as_confirmed(page: Page) -> list[str]:
    titles = page.locator(
        "li.fact:has(.fact__state--confirmed) .fact__title, "
        "#check:not(:has(.fact__state)) :is(.fact__title, .fact-row__name > p:first-child)"
    )
    return sorted([text.strip() for text in await titles.all_inner_texts()])


async def confirmed_names(app: RunningApp, database: Database) -> list[str]:
    facts = await read_confirmed_facts(await account_of(app), database=database)
    named = []
    for stored in facts:
        match stored.value.kind:
            case "job":
                named.append(stored.value.title or "")
            case "skill":
                named.append(stored.value.name)
    return sorted(named)


async def test_a_person_checks_what_was_read_from_their_resume(
    app: RunningApp, database: Database, use_model: UseModel
) -> None:
    await app.complete_setup()
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, "/setup/resume")
        await page.locator("#resume").set_input_files(RESUME)
        await press(page, "Send and continue")
        await page.wait_for_url(lambda url: not url.endswith("/setup/resume"))
        await page.goto(f"{app.url}/setup/resume")
        await open_streams(app, 1)
        await expect(page.get_by_role("link", name="Check what was read")).to_have_count(0)

        await read_uploaded(app, use_model, answer=ANSWER)

        await page.get_by_role("link", name="Check what was read").click()
        await page.wait_for_url(f"**{PATH}")
        await page.goto(f"{app.url}/")
        await page.get_by_role("link", name="Check what was read").click()
        await page.wait_for_url(f"**{PATH}")
        await expect(page.locator("#check-summary-heading")).to_have_text("4 things wait for you")
        first = page.locator("section[aria-labelledby=look-first-heading] li.fact")
        await expect(first).to_have_count(1)
        await expect(first.locator("blockquote")).to_be_visible()
        await expect(first).to_contain_text("Your resume has several dates here.")

        one_press = page.get_by_role("button", name="Confirm the 3 clear ones")
        await one_press.click()

        said = page.locator("#said")
        await expect(said).to_have_text("3 confirmed. 1 still needs a closer look.")
        await expect(said).to_be_focused()
        await after_the_quiet_moment(page)

        await page.get_by_role("button", name="This is right for Nursery hand").click()

        doubtful = fact(page, "Nursery hand")
        await expect(doubtful.locator(".fact__state")).to_have_text("Confirmed")
        await expect(doubtful.locator(".fact__state")).to_be_focused()
        await expect(page.locator("#announcer")).to_contain_text(
            "Nursery hand at Hillside Nursery: confirmed."
        )
        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        await expect(page.get_by_role("link", name="Continue to Jobs")).to_be_visible()
        await expect(page.locator("#look-first-heading")).to_have_text("You have looked at these")

        wrong = fact(page, "Grafting")
        await wrong.locator("summary", has_text="Remove").click()
        await wrong.get_by_role("button", name="Yes, remove it").click()

        removed = page.locator(".fact__removed")
        await expect(removed).to_contain_text("Removed Grafting.")
        await expect(removed).to_be_focused()
        await page.reload()
        assert await shown_as_confirmed(page) == ["Gardener", "Nursery hand", "Pruning"]
        assert await confirmed_names(app, database) == ["Gardener", "Nursery hand", "Pruning"]
        await chromium.close()


async def tab_to(page: Page, target: Locator) -> None:
    for _ in range(200):
        await page.keyboard.press("Tab")
        if await target.evaluate("item => item === document.activeElement"):
            return
    raise AssertionError("the keyboard does not reach it")


@pytest.mark.parametrize("scripts", [True, False])
async def test_the_same_path_by_keyboard_with_and_without_scripts(
    app: RunningApp, database: Database, scripts: bool
) -> None:
    await app.complete_setup()
    await read(
        database,
        await account_of(app),
        checked(
            experience=(employment("Orchard Works", position("Gardener")),),
            skills=(skill("Pruning"), skill("Grafting"), skill("Skills")),
        ),
    )
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH, scripts=scripts)

        one = page.get_by_role("button", name="This is right for Pruning")
        await tab_to(page, one)
        await page.keyboard.press("Enter")
        state = fact(page, "Pruning").locator(".fact__state")
        await expect(state).to_have_text("Confirmed")
        await expect(state if scripts else page.locator("#said")).to_be_focused()
        await after_the_quiet_moment(page)

        wrong = fact(page, "Grafting")
        await page.keyboard.press("Tab")
        await tab_to(page, wrong.locator("summary", has_text="Remove"))
        await page.keyboard.press("Enter")
        await tab_to(page, wrong.get_by_role("button", name="Yes, remove it"))
        await page.keyboard.press("Enter")
        said_removed = page.locator(".fact__removed, #said").filter(has_text="Removed")
        await expect(said_removed).to_be_visible()
        await expect(page.get_by_role("button", name="This is right for Grafting")).to_have_count(0)
        await expect(page.locator(".fact__removed" if scripts else "#said")).to_be_focused()
        await after_the_quiet_moment(page)

        await page.goto(f"{app.url}{PATH}")
        await page.locator("#confirm-all-form button").focus()
        await page.keyboard.press("Enter")
        await expect(page.locator("#said")).to_contain_text("confirmed.")
        await expect(page.locator("#said")).to_be_focused()
        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        assert await confirmed_names(app, database) == ["Gardener", "Pruning", "Skills"]
        await chromium.close()


async def delayed(route: Route) -> None:
    await asyncio.sleep(SLOW)
    await route.continue_()


async def answer_slowly(page: Page) -> None:
    await page.route(f"**{PATH}/**", delayed)


async def test_a_press_while_another_is_on_its_way_is_visibly_refused(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await read(
        database,
        await account_of(app),
        checked(skills=(skill("Pruning"), skill("Grafting"), skill("Budding"))),
    )
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await answer_slowly(page)
        everything = page.locator(CONFIRM_ALL)
        other = page.get_by_role("button", name="This is right for Grafting")

        await page.get_by_role("button", name="This is right for Pruning").click()

        for button in (everything, other):
            await expect(button).to_have_attribute("aria-disabled", "true")
        await everything.focus()
        await page.keyboard.press("Enter")
        await expect(page.locator("#check-summary-heading")).to_have_text("2 things wait for you")
        await expect(everything).not_to_have_attribute("aria-disabled", "true")
        await expect(other).not_to_have_attribute("aria-disabled", "true")
        assert await confirmed_names(app, database) == ["Pruning"]

        await everything.click()

        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        assert await confirmed_names(app, database) == ["Budding", "Grafting", "Pruning"]
        await chromium.close()


async def place_of(target: Locator) -> float:
    return float(await target.evaluate("item => item.getBoundingClientRect().top"))


@pytest.mark.parametrize("action", ["confirm", "remove"])
async def test_a_late_answer_leaves_the_person_where_they_scrolled_to(
    app: RunningApp, database: Database, action: Literal["confirm", "remove"]
) -> None:
    await app.complete_setup()
    skills = tuple(skill(f"Skill number {number}") for number in range(40))
    await read(database, await account_of(app), checked(skills=skills))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await answer_slowly(page)
        first = page.locator("li.fact").first
        if action == "confirm":
            await first.get_by_role("button", name="This is right for").click()
            done = page.locator(".fact__state--confirmed")
        else:
            await first.locator("summary", has_text="Remove").click()
            await first.get_by_role("button", name="Yes, remove it").click()
            done = page.locator(".fact__removed")
        lower = title(page, "Skill number 30")
        await lower.evaluate("item => item.scrollIntoView({block: 'center'})")
        before = await place_of(lower)

        await expect(done).to_be_focused()

        assert abs(await place_of(lower) - before) < 2
        await chromium.close()


@pytest.mark.parametrize(
    ("outcome", "landing"), [("read", "#check-summary-heading"), ("failed", "#check-empty")]
)
async def test_the_focus_is_kept_when_the_first_answer_replaces_the_page(
    app: RunningApp, database: Database, outcome: Literal["read", "failed"], landing: str
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    resume_id = await upload(database, account_id)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await open_streams(app, 1)
        await page.get_by_role("link", name="Continue to Jobs").focus()

        if outcome == "read":
            await finish(database, await claim(database, resume_id), checked(skills=(skill("R"),)))
        else:
            await fail_the_reading(database, resume_id)

        await expect(page.locator(landing)).to_be_focused()
        if outcome == "failed":
            await expect(page.locator("#check")).to_contain_text("Nothing could be read")
        await chromium.close()


async def test_focus_that_the_person_took_away_is_not_pulled_back(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Pruning"),)))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await open_streams(app, 1)
        await page.get_by_role("button", name="This is right for Pruning").focus()
        async with page.expect_response(lambda response: response.status == 204):
            await page.evaluate("htmx.trigger('#check-news', 'sse:resume')")
        await page.locator("h1").click()
        await page.evaluate(
            "document.addEventListener("
            "'htmx:afterSettle', () => document.body.setAttribute('data-settled', ''))"
        )

        await upload(database, account_id, version=2)

        await expect(page.locator("body[data-settled]")).to_be_attached()
        await expect(page.locator("#check-news .notice")).to_be_visible()
        assert await page.evaluate("document.activeElement === document.body")
        await chromium.close()


async def test_an_answer_that_arrives_before_the_last_one_settled_keeps_the_focus_due(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Pruning"), skill("Grafting"))))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        await page.clock.install()
        await page.goto(f"{app.url}{PATH}")
        await fill_access_form(page)
        await press(page, "Sign in")
        await page.goto(f"{app.url}{PATH}")
        await open_streams(app, 1)
        # A stopped clock holds htmx back from settling what it has swapped in.
        await page.clock.pause_at(await page.evaluate("Date.now() + 60000"))
        state = fact(page, "Pruning").locator(".fact__state")
        await page.get_by_role("button", name="This is right for Pruning").press("Enter")
        await expect(state).to_have_text("Confirmed")

        await upload(database, account_id, version=2)
        await expect(page.locator("#check-news .notice")).to_be_visible()
        await page.clock.run_for(1000)

        await expect(state).to_be_focused()
        await chromium.close()


async def test_the_one_notice_follows_a_reading_while_the_page_is_open(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Pruning"),)))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await open_streams(app, 1)
        await page.locator(CONFIRM_ALL).click()
        await expect(page.locator("#check-summary-heading")).to_have_text(
            "Everything here is confirmed"
        )
        notice = page.locator("#check-news .notice")
        reading = page.locator("main .notice").filter(has_text="resume")

        resume_id = await upload(database, account_id, version=2)
        await expect(notice).to_contain_text("Your resume is being read.")
        await expect(reading).to_have_count(1)
        await fail_the_reading(database, resume_id)
        await expect(notice).to_contain_text("could not read it.")
        await expect(reading).to_have_count(1)
        resume_id = await upload(database, account_id, version=3)
        await expect(notice).to_contain_text("Your resume is being read.")
        await expect(reading).to_have_count(1)
        await finish(
            database, await claim(database, resume_id), checked(skills=(skill("Pruning"),))
        )

        await expect(notice).to_have_count(0)
        await expect(reading).to_have_count(0)
        await chromium.close()


async def test_the_outcome_is_said_before_that_the_list_changed_elsewhere(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await read(
        database, await account_of(app), checked(skills=(skill("Pruning"), skill("Grafting")))
    )
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        elsewhere = await open_signed_in(chromium, app, PATH)
        removed = fact(elsewhere, "Grafting")
        await removed.locator("summary", has_text="Remove").click()
        await removed.get_by_role("button", name="Yes, remove it").click()
        await expect(elsewhere.locator(".fact__removed")).to_be_visible()

        await page.get_by_role("button", name="This is right for Pruning").click()

        said = page.locator("#said")
        await expect(said).to_have_text(
            "Confirmed Pruning. The list has also changed since it was shown to you. "
            "This is how it is now."
        )
        await expect(said).to_be_focused()
        await chromium.close()


async def test_removing_the_only_fact_leaves_the_page_a_reload_shows(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    await read(database, await account_of(app), checked(skills=(skill("Pruning"),)))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        only = fact(page, "Pruning")
        await only.locator("summary", has_text="Remove").click()

        await only.get_by_role("button", name="Yes, remove it").click()

        empty = page.locator(".empty__title")
        await expect(empty).to_have_text("No jobs, education or skills are listed here")
        await expect(page.locator("#said")).to_be_focused()
        await expect(page.get_by_text("Everything here is confirmed")).to_have_count(0)
        await page.reload()
        await expect(empty).to_have_text("No jobs, education or skills are listed here")
        await chromium.close()


async def propose_long_values(app: RunningApp, database: Database) -> None:
    skills = tuple(skill(f"Skill number {number}") for number in range(90))
    jobs = tuple(position(f"{UNBROKEN} {number}", start=2000 + number) for number in range(8))
    await read(
        database,
        await account_of(app),
        checked(
            experience=(
                employment(HINDI, *jobs),
                employment(UNBROKEN, position(HINDI, highlights=(UNBROKEN, HINDI * 20))),
            ),
            skills=(*skills, skill(UNBROKEN[:90]), skill(HINDI)),
        ),
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
async def test_a_hundred_long_facts_fit_a_narrow_screen(
    app: RunningApp, database: Database, theme: Literal["light", "dark"]
) -> None:
    await app.complete_setup()
    await propose_long_values(app, database)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(
            viewport=ViewportSize(width=320, height=640),
            color_scheme=theme,
            has_touch=True,
            is_mobile=True,
            reduced_motion="reduce",
        )
        page = await context.new_page()
        await page.goto(f"{app.url}{PATH}")
        await fill_access_form(page)
        await press(page, "Sign in")
        await page.goto(f"{app.url}{PATH}")
        await expect(page.locator("li.fact")).to_have_count(101)
        for summary in await page.locator("li.fact--card summary").all():
            await summary.click()

        assert await page.evaluate(SIDEWAYS) == 0
        assert await page.evaluate(SMALL_TARGETS) == []

        await page.locator(CONFIRM_ALL).click()
        await expect(
            page.get_by_text("Show", exact=False).and_(page.locator("summary *")).first
        ).to_be_visible()
        assert await page.evaluate(OVERLAPPING_TARGETS) == []
        await chromium.close()


async def test_a_new_reading_does_not_move_the_list_under_the_finger(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await read(database, account_id, checked(skills=(skill("Pruning"),)))
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await open_streams(app, 1)
        await upload(database, account_id, version=2)
        await expect(page.locator("#check-news")).to_contain_text("Your resume is being read.")
        await read(database, account_id, checked(skills=(skill("Budding"),)), version=2)

        show = page.get_by_role("link", name="Show it now")
        await expect(show).to_be_visible()
        await expect(title(page, "Pruning")).to_be_visible()
        await expect(title(page, "Budding")).to_have_count(0)
        await show.click()
        await expect(title(page, "Budding")).to_be_visible()
        await expect(title(page, "Pruning")).to_have_count(0)
        await chromium.close()


async def test_the_first_facts_appear_by_themselves(app: RunningApp, database: Database) -> None:
    await app.complete_setup()
    account_id = await account_of(app)
    await upload(database, account_id)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await open_streams(app, 1)
        await expect(page.get_by_text("This page updates by itself.")).to_be_visible()

        await read(database, account_id, checked(skills=(skill("Pruning"),)))

        await expect(title(page, "Pruning")).to_be_visible()
        await expect(page.locator("#announcer")).to_have_text("1 thing waits for you")
        await chromium.close()


async def test_a_person_is_led_to_the_lines_that_were_not_used(
    app: RunningApp, database: Database
) -> None:
    await app.complete_setup()
    unused = (
        UnusedLines(heading=None, numbers=(1,)),
        UnusedLines(heading=2, numbers=(3, 4)),
    )
    text = f"{HINDI}\nEXPERIENCE\nCook at Blue Door\n{UNBROKEN}"
    resume = checked(skills=(skill("Pruning"), skill("Grafting"))).model_copy(
        update={"unused_lines": unused}
    )
    await read(database, await account_of(app), resume, text=text)
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await open_signed_in(chromium, app, PATH)
        await page.set_viewport_size({"width": 320, "height": 640})
        section = page.locator("#unused")
        await expect(page.locator("#check-summary")).to_contain_text(
            "3 lines of your resume are not used here."
        )

        await page.get_by_role("link", name="See if something is missing").press("Enter")

        await expect(section).to_be_in_viewport()
        await expect(section).to_contain_text("Cook at Blue Door")
        assert await page.evaluate(SIDEWAYS) == 0
        await page.get_by_role("button", name="This is right for Grafting").click()
        await expect(fact(page, "Grafting").locator(".fact__state")).to_have_text("Confirmed")
        await expect(section).to_contain_text("Cook at Blue Door")
        await chromium.close()
