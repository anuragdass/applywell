from collections.abc import Awaitable, Callable
from itertools import product
from typing import Literal
from uuid import UUID, uuid4

import pytest
from playwright.async_api import Browser, Locator, Page, Route, expect
from sqlalchemy import delete, exc, select

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobDecisionRecord, JobPostingRecord
from applywell.schemas.job_decisions import Decision, DecisionAction
from applywell.services import open_jobs
from applywell.services.job_decisions import decide_on_job
from applywell.services.profile import save_job_preferences
from applywell.web.routes import jobs
from tests.conftest import eventually
from tests.services.test_open_jobs import Job, add_board, add_job, days_before
from tests.web.conftest import (
    EMAIL,
    RECORD_PRESSES_SENT,
    RunningApp,
    after_the_quiet_moment,
    stop_the_clock,
    the_answer_has_arrived,
)
from tests.web.test_browser import fill_access_form
from tests.web.test_check_browser import SMALL_TARGETS
from tests.web.test_jobs import PREFERENCES, add_jobs, left_out_job

SIDEWAYS_OVERFLOW = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
LONG_TITLE = "Senior Donaudampfschifffahrtsgesellschaftskapitänsausbildungsleiter " * 3
RIGHT_TO_LEFT = "مهندس برمجيات أول"


async def open_jobs_page(chromium: Browser, app: RunningApp, *, javascript: bool = True) -> Page:
    context = await chromium.new_context(java_script_enabled=javascript)
    context.set_default_timeout(10_000)
    page = await context.new_page()
    await page.goto(f"{app.url}/login")
    await fill_access_form(page)
    await page.get_by_role("button", name="Sign in").click()
    await expect(page).to_have_url(f"{app.url}/")
    await page.get_by_role("link", name="Jobs", exact=True).click()
    await expect(page).to_have_url(f"{app.url}/jobs")
    return page


async def three_jobs(app: RunningApp, database: Database) -> list[UUID]:
    await app.complete_setup(EMAIL)
    return await add_jobs(database, "Gardener", "Baker", "Cooper")


def name(title: str) -> str:
    return f"{title} at Example Orchard"


async def test_a_person_decides_on_jobs_and_takes_a_choice_back(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    page = await open_jobs_page(chromium, quiet_app)
    link = page.get_by_role("link", name="Gardener (opens")
    await expect(link).to_have_attribute("href", "https://jobs.example.com/1")
    await expect(link).to_have_attribute("target", "_blank")

    await page.get_by_role("button", name=f"Apply for me as {name('Gardener')}").press("Enter")
    undo_apply = page.get_by_role("button", name=f"Undo for {name('Gardener')}")
    await expect(undo_apply).to_be_focused()
    await expect(undo_apply).to_have_accessible_description("Saved: you want to apply")
    await page.get_by_role("button", name=f"Skip {name('Baker')}").click()
    await expect(page.get_by_role("button", name=f"Undo for {name('Baker')}")).to_be_visible()
    await after_the_quiet_moment(page)
    await page.get_by_role("button", name=f"Undo for {name('Baker')}").click()
    await expect(page.get_by_role("button", name=f"Skip {name('Baker')}")).to_be_visible()
    await after_the_quiet_moment(page)
    await expect(page.get_by_role("heading", level=3)).to_have_count(3)
    await page.get_by_role("button", name=f"Skip {name('Baker')}").click()
    await expect(page.get_by_role("button", name=f"Undo for {name('Baker')}")).to_be_visible()

    await page.reload()

    await expect(page.get_by_role("heading", level=3)).to_have_count(1)
    await expect(page.get_by_role("heading", level=3)).to_contain_text("Cooper")
    await expect(page.get_by_role("heading", level=2, name="1 open job")).to_be_visible()


async def test_without_javascript_a_person_goes_to_all_jobs_and_back(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    account_id = await quiet_app.create_account(EMAIL)
    await save_job_preferences(account_id, PREFERENCES, database=database)
    page = await open_jobs_page(chromium, quiet_app, javascript=False)
    headings = page.get_by_role("heading", level=3)
    await expect(headings).to_have_count(1)

    await page.get_by_role("link", name="Show all open jobs in my countries").click()
    await expect(page).to_have_url(f"{quiet_app.url}/jobs?show=all")
    await expect(headings).to_have_count(3)

    await page.get_by_role("link", name="Back to Jobs that fit you").press("Enter")
    await expect(page).to_have_url(f"{quiet_app.url}/jobs")
    await expect(headings).to_have_count(1)


async def test_two_tabs_on_one_job_end_in_the_state_chosen_last(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    first = await open_jobs_page(chromium, quiet_app)
    second = await first.context.new_page()
    await second.goto(f"{quiet_app.url}/jobs")

    await first.get_by_role("button", name=f"Apply for me as {name('Gardener')}").click()
    await expect(first.get_by_role("button", name=f"Undo for {name('Gardener')}")).to_be_visible()
    await second.get_by_role("button", name=f"Skip {name('Gardener')}").dblclick()

    await expect(second.locator(".job").first).to_contain_text("Skipped")
    await expect(second.locator("#notices")).to_be_hidden()


async def test_without_javascript_a_job_has_its_own_page_to_undo_on(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    job_ids = await three_jobs(quiet_app, database)
    page = await open_jobs_page(chromium, quiet_app, javascript=False)

    await page.get_by_role("button", name=f"Apply for me as {name('Gardener')}").click()

    await expect(page).to_have_url(f"{quiet_app.url}/jobs/{job_ids[0]}")
    await expect(page.locator(".job")).to_contain_text("Saved: you want to apply")
    await page.get_by_role("button", name=f"Undo for {name('Gardener')}").click()
    await expect(
        page.get_by_role("button", name=f"Apply for me as {name('Gardener')}")
    ).to_be_visible()
    await page.get_by_role("button", name=f"Skip {name('Gardener')}").click()
    await expect(page.locator(".job")).to_contain_text("Skipped")
    await page.get_by_role("link", name="Back to Jobs").click()
    await expect(page).to_have_url(f"{quiet_app.url}/jobs")
    await expect(page.get_by_role("heading", level=3)).to_have_count(2)


@pytest.mark.parametrize(
    "screen", [(width, scheme) for width in (320, 768, 1440) for scheme in ("light", "dark")]
)
async def test_the_pages_never_scroll_sideways(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    screen: tuple[int, Literal["light", "dark"]],
) -> None:
    width, scheme = screen
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 2)
    await quiet_app.complete_setup(EMAIL)
    job_ids = await add_jobs(database, LONG_TITLE, RIGHT_TO_LEFT, "Cooper", "Baker", "Miller")
    page = await open_jobs_page(chromium, quiet_app)
    await page.set_viewport_size({"width": width, "height": 800})
    await page.emulate_media(color_scheme=scheme)

    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0
    await page.get_by_role("link", name="Show older jobs").click()
    await expect(page.get_by_text("These are older jobs.")).to_be_visible()
    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0
    await page.goto(f"{quiet_app.url}/jobs/{job_ids[0]}")
    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0


async def test_chosen_jobs_fit_every_width_with_text_twice_as_large(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    page = await open_jobs_page(chromium, quiet_app)
    await page.get_by_role("button", name=f"Apply for me as {name('Gardener')}").click()
    await page.get_by_role("button", name=f"Skip {name('Baker')}").click()
    await expect(page.get_by_text("Skipped")).to_be_visible()
    await page.evaluate("document.documentElement.style.fontSize = '200%'")
    for width in (320, 768, 1024, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0, width


async def one_job_in(database: Database, *places: tuple[str, ...]) -> list[UUID]:
    board_id = await add_board(database, "board", "Example Orchard")
    same_job = uuid4()
    return [
        await add_job(
            database,
            board_id,
            "Gardener",
            Job(markets=("india",), published=days_before(age), same_job=same_job, places=place),
        )
        for age, place in enumerate(places)
    ]


async def test_another_place_of_a_job_is_opened_and_chosen_with_the_keyboard(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await quiet_app.complete_setup(EMAIL)
    first, second, _ = await one_job_in(database, ("Pune",), ("Nashik", "Remote"), ())
    page = await open_jobs_page(chromium, quiet_app)
    await expect(page.get_by_role("heading", level=3)).to_have_count(1)
    other = page.get_by_role("link", name="Nashik or Remote")
    await expect(other).to_be_hidden()

    await page.locator("summary", has_text="Same job in 2 other places").press("Enter")
    await expect(page.get_by_role("link", name="Place not given")).to_be_visible()
    assert await other.inner_text() == "Nashik or Remote"
    await other.press("Enter")
    await expect(page).to_have_url(f"{quiet_app.url}/jobs/{second}")
    await page.get_by_role("button", name=f"Apply for me as {name('Gardener')}").press("Enter")
    await expect(page.locator(".job")).to_contain_text("Saved: you want to apply")

    await page.goto(f"{quiet_app.url}/jobs/{first}")
    await page.get_by_text("Same job in 2 other places").click()
    chosen = page.locator(".job__copies li").filter(has=other)
    await expect(chosen).to_contain_text("You chose this one")
    await page.goto(f"{quiet_app.url}/jobs")
    await expect(page.get_by_role("heading", level=3)).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "text_size"),
    [(320, "100%"), (768, "100%"), (1440, "100%"), (320, "200%")],
)
async def test_the_other_places_fit_every_width(
    chromium: Browser, quiet_app: RunningApp, database: Database, width: int, text_size: str
) -> None:
    await quiet_app.complete_setup(EMAIL)
    await one_job_in(database, ("Pune",), ("Thiruvananthapuram" * 5, "Remote"), ("مدينة",))
    page = await open_jobs_page(chromium, quiet_app)
    await page.get_by_text("Same job in 2 other places").click()
    await page.set_viewport_size({"width": width, "height": 800})
    await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)

    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0
    assert await page.evaluate(SMALL_TARGETS) == []
    for link in await page.locator(".job__copies .link").all():
        box = await link.bounding_box()
        assert box
        assert box["height"] >= 44


def stored(database: Database) -> Callable[[], Awaitable[str | None]]:
    async def read() -> str | None:
        async with database.unit_of_work() as session:
            return await session.scalar(select(JobDecisionRecord.decision))

    return read


async def press_twice(page: Page, button: Locator, way: str, gap_ms: int) -> None:
    if way == "mouse":
        await button.scroll_into_view_if_needed()
        box = await button.bounding_box()
        assert box
        await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await page.mouse.down(click_count=1)
        await page.mouse.up(click_count=1)
        await the_answer_has_arrived(page)
        await page.clock.run_for(gap_ms)
        await page.mouse.down(click_count=2)
        await page.mouse.up(click_count=2)
        return
    await button.focus()
    if way == "enter":
        await page.keyboard.press("Enter")
        await the_answer_has_arrived(page)
        await page.clock.run_for(gap_ms)
        await page.keyboard.press("Enter")
        return
    # Held for longer than the quiet moment, repeating as a keyboard does.
    await page.keyboard.down("Enter")
    await the_answer_has_arrived(page)
    for _ in range(29):
        await page.clock.run_for(gap_ms)
        await page.keyboard.down("Enter")
    await page.keyboard.up("Enter")


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize(
    "press",
    [
        ("apply", None),
        ("skip", None),
        ("undo", "apply"),
        ("undo", "skip"),
    ],
)
async def test_a_double_press_does_only_what_the_first_press_asked(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    width: int,
    press: tuple[str, Decision | None],
) -> None:
    choice, before = press
    await quiet_app.complete_setup(EMAIL)
    [job_id] = await add_jobs(database, "Gardener")
    account_id = await quiet_app.create_account(EMAIL)
    page = await open_jobs_page(chromium, quiet_app)
    await page.set_viewport_size({"width": width, "height": 800})
    await page.add_init_script(RECORD_PRESSES_SENT)
    await stop_the_clock(page)
    sent: list[str] = []
    page.on(
        "request", lambda request: sent.append(request.url) if request.method == "POST" else None
    )
    expected = None if choice == "undo" else choice

    for way, gap_ms in [(way, gap) for way in ("mouse", "enter") for gap in (30, 120, 200, 400)] + [
        ("held", 33)
    ]:
        action: DecisionAction = "undo" if before is None else before
        await decide_on_job(account_id, job_id, action, database=database)
        await page.goto(f"{quiet_app.url}/jobs/{job_id}")
        sent.clear()

        await press_twice(page, page.locator(f".job button[value={choice}]"), way, gap_ms)
        await page.wait_for_timeout(300)

        assert (way, gap_ms, len(sent), await stored(database)()) == (way, gap_ms, 1, expected)


async def test_a_job_shows_its_answer_also_when_its_form_was_drawn_again_meanwhile(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    page = await open_jobs_page(chromium, quiet_app)
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    async def holding() -> bool:
        return bool(held)

    await page.route("**/decision", hold)
    skip = page.locator(".job", has_text="Gardener").locator("button[value=skip]")
    await skip.click()
    await eventually(holding)
    await skip.evaluate("button => button.form.replaceWith(button.form.cloneNode(true))")
    await held.pop().continue_()

    await expect(page.get_by_role("button", name=f"Undo for {name('Gardener')}")).to_be_visible()


async def test_a_deliberate_undo_a_second_later_works(
    chromium: Browser, quiet_app: RunningApp, database: Database
) -> None:
    await three_jobs(quiet_app, database)
    page = await open_jobs_page(chromium, quiet_app)
    skip = page.get_by_role("button", name=f"Skip {name('Gardener')}")
    undo = page.get_by_role("button", name=f"Undo for {name('Gardener')}")

    await skip.click()
    await expect(undo).to_be_focused()
    await expect(undo).not_to_have_attribute("aria-disabled", "true")
    await page.wait_for_timeout(1_000)
    await undo.click()

    await expect(skip).to_be_visible()


FAILURES = {
    "lost": "Applywell did not answer",
    "403": "That did not go through",
    "404": "Page not found",
    "422": "That did not go through",
    "500": "Something went wrong",
    "503": "Temporarily unavailable",
}


async def make_the_choice_fail(
    failure: str, card: Locator, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def break_down(*_: object, **__: object) -> None:
        raise exc.TimeoutError("QueuePool limit reached") if failure == "503" else RuntimeError

    async def spoil(route: Route) -> None:
        sent = route.request.post_data or ""
        await route.continue_(post_data=sent.replace("decision=skip", "decision=later"))

    page = card.page
    if failure == "lost":
        await page.route("**/decision", lambda route: route.abort())
    elif failure == "403":
        await card.locator("[name=csrf_token]").evaluate("item => { item.value = 'stale' }")
    elif failure == "404":
        job_id = (await card.get_attribute("id") or "").removeprefix("job-")
        async with database.unit_of_work() as session:
            await session.execute(
                delete(JobPostingRecord).where(JobPostingRecord.id == UUID(job_id))
            )
    elif failure == "422":
        await page.route("**/decision", spoil)
    else:
        monkeypatch.setattr(jobs, "decide_on_job", break_down)


# On a phone the menu covers the end of the window.
SPACE_BELOW = """item => {
  const menu = document.querySelector(".nav").getBoundingClientRect();
  const end = menu.left > 0 || menu.top < innerHeight / 2 ? innerHeight : menu.top;
  return end - item.getBoundingClientRect().bottom;
}"""
SCREENS = ((320, 640), (390, 800), (1440, 800))


@pytest.mark.parametrize("case", [*product(FAILURES, SCREENS)])
async def test_a_failed_choice_is_told_where_it_was_pressed(
    chromium: Browser,
    quiet_app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, tuple[int, int]],
) -> None:
    failure, (width, height) = case
    await quiet_app.complete_setup(EMAIL)
    job_ids = await add_jobs(database, *[f"Gardener {number}" for number in range(25)])
    page = await open_jobs_page(chromium, quiet_app)
    await page.set_viewport_size({"width": width, "height": height})
    card = page.locator(f"#job-{job_ids[19]}")
    skip = card.locator("button[value=skip]")
    words = FAILURES[failure]
    await make_the_choice_fail(failure, card, database, monkeypatch)
    await skip.evaluate("item => item.scrollIntoView({ block: 'end' })")
    assert await skip.evaluate(SPACE_BELOW) < 12

    await skip.click()

    message = card.get_by_role("alert")
    await expect(message).to_contain_text(words)
    # Scrolling stops on a fraction of a pixel.
    await expect(message).to_be_in_viewport(ratio=0.99)
    await expect(skip).to_be_in_viewport(ratio=0.99)
    assert await skip.evaluate(SPACE_BELOW) > -1
    assert await message.evaluate(SPACE_BELOW) > -1
    await expect(page.get_by_text(words)).to_have_count(1)
    await expect(page.locator("#notices")).to_be_empty()
    await expect(skip).to_be_focused()

    if failure == "lost":
        await page.unroute("**/decision")
        await skip.click()
        await expect(card).to_contain_text("Skipped")
        await expect(card.get_by_role("alert")).to_be_empty()


@pytest.mark.parametrize("width", [320, 768, 1440])
async def test_what_a_job_left_out_asks_for_is_added_from_its_card(
    chromium: Browser, app: RunningApp, database: Database, settings: Settings, width: int
) -> None:
    await left_out_job(app, database, settings)
    page = await open_jobs_page(chromium, app)
    await page.set_viewport_size({"width": width, "height": 900})
    await page.get_by_role("link", name="Show jobs left out").press("Enter")
    await expect(page.get_by_role("heading", name="1 job left out")).to_be_visible()
    assert await page.evaluate(SIDEWAYS_OVERFLOW) == 0
    assert await page.evaluate(SMALL_TARGETS) == []

    await page.get_by_role("link", name="Add Espalier & topiary if you have it").press("Enter")

    await expect(page.get_by_label("Skills")).to_have_value("Espalier & topiary")
    await page.get_by_role("button", name="Save").press("Enter")
    await expect(page.locator("#said")).to_contain_text("Espalier & topiary")
