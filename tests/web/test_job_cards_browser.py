from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest
from playwright.async_api import BrowserContext, Page, Route, async_playwright, expect

from applywell.web.job_cards import JobCard, JobState
from applywell.web.job_samples import job_card_samples
from applywell.web.middleware.headers import SECURITY_HEADERS
from applywell.web.templating import environment
from tests.web.conftest import RunningApp

NAME = "Backend Engineer, Payments at Marrow & Pine"
CARD = '{% import "macros/jobs.html" as jobs %}{{ jobs.job_card(job, "token") }}'
PAGE = """{% extends "app.html" %}{% import "macros/jobs.html" as jobs %}
{% block content %}<h1>Jobs</h1>{% call jobs.job_items() %}
{% for job in cards %}{{ jobs.job_card(job, "token") }}{% endfor %}{% endcall %}{% endblock %}"""
AFTER: dict[str, JobState] = {"apply": "will_apply", "skip": "skipped", "undo": "undecided"}


@dataclass
class JobsPage:
    page: Page
    cards: list[JobCard]
    sent: list[dict[str, list[str]]] = field(default_factory=list)
    closed: bool = False

    async def serve(self, route: Route) -> None:
        request = SimpleNamespace(url=SimpleNamespace(path="/jobs"))
        html = environment.from_string(PAGE).render(
            cards=self.cards, request=request, answer_limit_ms=5000, session_csrf_token="token"
        )
        await route.fulfill(body=html, content_type="text/html", headers=dict(SECURITY_HEADERS))

    async def decide(self, route: Route) -> None:
        choice = parse_qs(route.request.post_data or "")
        self.sent.append(choice)
        state = "closed" if self.closed else AFTER[choice["decision"][0]]
        self.cards[0] = self.cards[0].model_copy(update={"state": state})
        if "hx-request" in route.request.headers:
            html = environment.from_string(CARD).render(job=self.cards[0])
            await route.fulfill(body=html, content_type="text/html")
        else:
            await self.serve(route)


@pytest.fixture
async def jobs(browser: BrowserContext, quiet_app: RunningApp) -> JobsPage:
    return await open_jobs(await browser.new_page(), quiet_app)


async def open_jobs(page: Page, app: RunningApp) -> JobsPage:
    samples = job_card_samples("test")
    cards = [
        samples[name].model_copy(update={"decision_path": "/decide"}) for name in ("both", "for")
    ]
    shown = JobsPage(page, cards)
    await page.route("**/jobs", shown.serve)
    await page.route("**/decide", shown.decide)
    await page.goto(f"{app.url}/jobs")
    return shown


@pytest.mark.parametrize(
    ("label", "choice", "outcome"),
    [
        (f"Apply for me as {NAME}", "apply", "Applywell will apply"),
        (f"Skip {NAME}", "skip", "Skipped"),
    ],
)
async def test_a_choice_moves_focus_to_undo_and_undo_moves_it_back(
    jobs: JobsPage, label: str, choice: str, outcome: str
) -> None:
    page = jobs.page
    button = page.get_by_role("button", name=label, exact=True)
    undo = page.get_by_role("button", name=f"Undo for {NAME}", exact=True)
    await page.set_viewport_size({"width": 320, "height": 640})
    other = page.locator(".job").nth(1)
    place = await other.evaluate("item => item.offsetTop")

    await button.press("Enter")

    await expect(undo).to_be_focused()
    await expect(undo).to_have_accessible_description(outcome)
    assert await other.evaluate("item => item.offsetTop") == place
    # Until htmx has settled the new button, it keeps the attributes of the one it replaced.
    await expect(page.locator(".htmx-settling")).to_have_count(0)
    await undo.press("Enter")
    await expect(button).to_be_focused()
    assert [(sent["decision"], sent["csrf_token"]) for sent in jobs.sent] == [
        ([choice], ["token"]),
        (["undo"], ["token"]),
    ]


@pytest.mark.parametrize("choice", ["apply", "skip"])
@pytest.mark.parametrize("undone", [False, True])
async def test_focus_goes_to_the_words_when_the_job_turns_out_closed(
    jobs: JobsPage, choice: str, undone: bool
) -> None:
    page = jobs.page
    first = page.locator(".job").first
    if undone:
        await first.locator(f"[value={choice}]").press("Enter")
        await expect(first.locator("[value=undo]")).to_be_focused()
        await expect(page.locator(".htmx-settling")).to_have_count(0)
    jobs.closed = True

    await first.locator(f"[value={'undo' if undone else choice}]").press("Enter")

    await expect(first).to_have_class("job job--closed")
    await expect(page.locator(":focus")).to_have_text("No longer open")
    await page.keyboard.press("Tab")
    await expect(page.locator(".job").nth(1).get_by_role("link")).to_be_focused()


async def test_apply_takes_the_room_a_wider_phone_gives(jobs: JobsPage) -> None:
    actions = jobs.page.locator(".job__actions").first
    widths: list[list[float]] = []
    for width in (320, 430):
        await jobs.page.set_viewport_size({"width": width, "height": 800})
        widths.append(
            await actions.locator("button").evaluate_all(
                "items => items.map((item) => item.getBoundingClientRect().width)"
            )
        )

    (apply, skip), (wider_apply, wider_skip) = widths
    assert wider_skip == pytest.approx(skip, abs=1)
    assert wider_apply > 1.8 * wider_skip
    assert wider_apply > apply


async def test_a_second_press_while_saving_sends_nothing(jobs: JobsPage) -> None:
    page = jobs.page
    held: list[Route] = []

    async def hold(route: Route) -> None:
        held.append(route)

    await page.unroute("**/decide")
    await page.route("**/decide", hold)
    skip = page.locator(".job").first.locator("[value=skip]")
    apply = page.locator(".job").first.locator("[value=apply]")
    await skip.click()

    await expect(skip).to_have_accessible_name(f"Skipping {NAME}")
    await expect(apply).to_have_attribute("aria-disabled", "true")
    await apply.click(force=True)
    await skip.click(force=True)
    assert len(held) == 1
    await jobs.decide(held[0])
    await expect(page.locator(".job").first).to_contain_text("Skipped")


async def test_without_javascript_a_choice_is_still_sent(quiet_app: RunningApp) -> None:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        context = await chromium.new_context(java_script_enabled=False)
        jobs = await open_jobs(await context.new_page(), quiet_app)

        await jobs.page.get_by_role("button", name=f"Skip {NAME}", exact=True).click()

        await expect(jobs.page.locator(".job").first).to_contain_text("Skipped")
        assert jobs.sent[0]["decision"] == ["skip"]
        await chromium.close()


async def test_the_keyboard_follows_the_order_of_reading(jobs: JobsPage) -> None:
    page = jobs.page
    await page.locator(".job a").first.focus()
    order: list[str] = []
    for _ in range(4):
        order.append(await page.evaluate("document.activeElement.textContent.trim().slice(0, 12)"))
        await page.keyboard.press("Tab")

    assert order == ["Backend Engi", "Apply for me", "Skip Backend", "Backend Engi"]


async def test_the_two_choices_share_a_line_on_a_phone_and_keep_apart(jobs: JobsPage) -> None:
    await jobs.page.set_viewport_size({"width": 320, "height": 640})
    actions = jobs.page.locator(".job__actions").first
    apply = await actions.locator("[value=apply]").bounding_box()
    skip = await actions.locator("[value=skip]").bounding_box()

    assert apply
    assert skip
    assert apply["y"] == skip["y"]
    assert skip["x"] - (apply["x"] + apply["width"]) >= 8
    assert apply["width"] > skip["width"]
