from datetime import UTC, datetime
from uuid import UUID, uuid7

import pytest
from httpx2 import URL
from playwright.async_api import Browser, expect

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.open_jobs import ListNews, NewsView, SkillSearchState
from applywell.schemas.profile import FullName
from applywell.services.profile import save_job_preferences, save_user_fact
from applywell.web.job_news import (
    LOOKED_UP,
    NOT_FINISHED,
    PROFILE_CHANGED,
    ShownList,
    news_sentence,
)
from tests.services.test_fitting_jobs import has_skills, refresh_postings
from tests.services.test_open_jobs import Job, add_board, add_job
from tests.services.test_skill_matching import run_due
from tests.web.conftest import RunningApp
from tests.web.markup import element, elements
from tests.web.test_check_browser import SMALL_TARGETS
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_jobs import PREFERENCES
from tests.web.test_jobs_browser import open_jobs_page

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
ROLE = PREFERENCES.roles[0]


@pytest.fixture
async def account(app: RunningApp, database: Database) -> UUID:
    await app.complete_setup()
    account_id = await app.create_account()
    await save_job_preferences(account_id, PREFERENCES, database=database)
    return account_id


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


async def add_new(database: Database, board_id: UUID) -> None:
    await add_job(database, board_id, ROLE, Job(job_id=uuid7(), markets=("india",)))


@pytest.mark.parametrize(
    ("view", "before", "now", "count", "words"),
    [
        ("matching", "up_to_date", "up_to_date", 0, None),
        ("matching", "up_to_date", "up_to_date", 1, "1 new job fits you."),
        ("matching", "up_to_date", "failed", 1200, "1,200 new jobs fit you."),
        ("all", "up_to_date", "up_to_date", 2, "2 new jobs in your countries."),
        ("matching", "looking_up", "looking_up", 0, None),
        ("matching", "looking_up", "up_to_date", 3, LOOKED_UP),
        ("matching", "looking_up", "failed", 0, NOT_FINISHED),
        ("matching", "failed", "failed", 0, None),
    ],
)
def test_the_news_is_one_plain_sentence(
    view: NewsView, before: SkillSearchState, now: SkillSearchState, count: int, words: str | None
) -> None:
    shown = ShownList(view=view, profile_version="1", read_at=NOW, search=before)

    assert (
        news_sentence(ListNews(new_jobs=count, skill_search=now, profile_version="1"), shown)
        == words
    )


@pytest.mark.parametrize("show", ["", "?show=all", "?show=more"])
async def test_each_list_asks_for_its_own_news(
    app: RunningApp, database: Database, account: UUID, board_id: UUID, show: str
) -> None:
    await add_new(database, board_id)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(f"/jobs{show}")).text
        ask = element(page, "jobs-news").attributes["hx-get"]
        assert ask
        assert (await client.get(ask)).status_code == 204

        await add_new(database, board_id)
        told = await client.get(ask)
        again = await client.get(ask, params={**query_of(ask), "told": words_in(told.text)})

    assert ("in your countries" if show == "?show=all" else "1 new job fits you.") in told.text
    link = element(told.text, "jobs-show").attributes["href"]
    assert link == ("/jobs?show=all" if show == "?show=all" else "/jobs")
    assert again.status_code == 204


@pytest.mark.parametrize("show", ["", "?show=all", "?show=more"])
async def test_each_list_says_when_the_profile_it_was_made_from_has_changed(
    app: RunningApp, database: Database, account: UUID, show: str
) -> None:
    async with app.signed_in_client() as (client, _):
        ask = element((await client.get(f"/jobs{show}")).text, "jobs-news").attributes["hx-get"]
        assert ask
        await save_user_fact(account, FullName(name="Robin Reed"), database=database)
        renamed = await client.get(ask)
        await has_skills(database, account, "Docker")
        told = await client.get(ask)

    assert renamed.status_code == 204
    assert PROFILE_CHANGED in told.text
    assert element(told.text, "jobs-show").attributes["href"] == f"/jobs{show}"


async def test_an_open_list_of_jobs_follows_the_profile(
    chromium: Browser, app: RunningApp, database: Database, account: UUID
) -> None:
    page = await open_jobs_page(chromium, app)
    await has_skills(database, account, "Docker")
    news = page.locator("#jobs-news")
    await expect(news).to_contain_text(PROFILE_CHANGED)
    await news.get_by_role("link", name="Show it now").click()
    await expect(news.locator(".notice")).to_have_count(0)
    await page.context.close()


def query_of(path: str) -> dict[str, str]:
    return dict(URL(path).params)


def words_in(page: str) -> str:
    [told] = [item for item in elements(page) if item.attributes.get("name") == "told"]
    return told.attributes["value"] or ""


async def test_news_that_is_no_longer_true_is_taken_back(
    app: RunningApp, database: Database, account: UUID
) -> None:
    async with app.signed_in_client() as (client, _):
        ask = element((await client.get("/jobs")).text, "jobs-news").attributes["hx-get"]
        assert ask
        answer = await client.get(ask, params={**query_of(ask), "told": "1 new job fits you."})

    assert answer.status_code == 200
    assert "notice" not in answer.text


async def test_a_question_that_makes_no_sense_is_refused(app: RunningApp, account: UUID) -> None:
    async with app.client() as stranger:
        assert (await stranger.get("/jobs/news")).headers["Location"].startswith("/login")
    async with app.signed_in_client() as (client, _):
        for question in ("", "?view=all&search=failed&read_at=never", "?view=x"):
            assert (await client.get(f"/jobs/news{question}")).status_code == 422


@pytest.mark.usefixtures("account")
async def test_new_jobs_are_announced_and_leave_the_list_where_it_is(
    chromium: Browser,
    app: RunningApp,
    database: Database,
    settings: Settings,
    board_id: UUID,
) -> None:
    await add_new(database, board_id)
    await run_due(database, settings)
    page = await open_jobs_page(chromium, app)
    await expect(page.locator(".jobs > li")).to_have_count(1)

    await add_new(database, board_id)
    await refresh_postings(database)
    await run_due(database, settings)

    news = page.locator("#jobs-news")
    await expect(news).to_contain_text("1 new job fits you.")
    await expect(page.locator(".jobs > li")).to_have_count(1)
    for width, text_size in ((320, "100%"), (768, "100%"), (1440, "100%"), (320, "200%")):
        await page.set_viewport_size({"width": width, "height": 900})
        await page.evaluate("size => document.documentElement.style.fontSize = size", text_size)
        assert await page.evaluate(SIDEWAYS) == 0, (text_size, width)
        assert await page.evaluate(SMALL_TARGETS) == [], (text_size, width)
    await news.get_by_role("link").click()
    await expect(page.locator(".jobs > li")).to_have_count(2)
    await expect(news.locator(".notice")).to_have_count(0)
    await page.context.close()


async def test_the_page_says_when_the_search_by_skills_is_done(
    chromium: Browser, app: RunningApp, database: Database, settings: Settings, account: UUID
) -> None:
    await has_skills(database, account, "wound care", "motor controls")
    page = await open_jobs_page(chromium, app)
    await expect(page.get_by_text("are still being looked up")).to_be_visible()

    await run_due(database, settings)

    await expect(page.locator("#jobs-news")).to_contain_text(LOOKED_UP)
    await page.get_by_role("link", name="Show the new jobs").click()
    await expect(page.get_by_text("are still being looked up")).to_have_count(0)
    await page.context.close()
