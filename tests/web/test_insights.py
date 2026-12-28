from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from playwright.async_api import Browser

from applywell.db.connection import Database
from applywell.schemas.insights import Insights, SkillCount
from applywell.web.insights_view import insights_page
from tests.services.requirement_fit.asking import Asks
from tests.services.test_fitting_jobs import wants
from tests.services.test_insights import NOTHING, Ended, end
from tests.web.conftest import RunningApp
from tests.web.test_applications_browser import SMALL_TARGETS
from tests.web.test_check_browser import open_signed_in
from tests.web.test_fields_browser import SIDEWAYS
from tests.web.test_skills import DOCKER, read_jobs

WELDING = Asks("skill", ("Welding",))
PATH = "/applications/insights"
TODAY = date(2026, 3, 18)


@pytest.fixture
async def account(app: RunningApp) -> UUID:
    await app.complete_setup()
    return await app.create_account()


def page_of(insights: Insights, **changes: object) -> dict[str, list[tuple[str, int, int]]]:
    page = insights_page(insights.model_copy(update=changes), TODAY)
    return {
        split.name: [(row.label, row.count, row.percent) for row in split.rows]
        for split in page.splits
    }


def test_a_split_needs_enough_applications_and_two_groups() -> None:
    platforms = {"greenhouse": 1, "lever": 4}

    assert page_of(NOTHING, applied=4, platforms=platforms) == {}
    assert page_of(NOTHING, applied=5, platforms={"lever": 5}) == {}
    assert page_of(NOTHING, applied=5, platforms=platforms) == {
        "platforms": [("Lever", 4, 100), ("Greenhouse", 1, 25)]
    }


def test_weeks_without_any_application_are_not_shown() -> None:
    weeks = {date(2026, 3, 9): 0, date(2026, 3, 16): 0}

    assert page_of(NOTHING, applied=5, weeks=weeks) == {}


def test_weeks_countries_and_fit_are_said_in_words() -> None:
    shown = page_of(
        NOTHING,
        applied=6,
        weeks={date(2026, 3, 2): 4, date(2026, 3, 9): 0, date(2026, 3, 16): 2},
        markets={frozenset({"india", "us"}): 5, frozenset(): 1},
        shown_by_profile={"less": 2, "everything": 4},
    )

    assert shown["weeks"] == [
        ("Week of 2 March", 4, 100),
        ("Last week", 0, 0),
        ("This week", 2, 50),
    ]
    assert [label for label, _, _ in shown["markets"]] == [
        "United States or India",
        "Not clear from the post",
    ]
    assert [label for label, _, _ in shown["fit"]] == ["Everything required", "Less than that"]


def test_a_name_from_a_post_is_shown_without_hidden_characters() -> None:
    page = insights_page(
        NOTHING.model_copy(update={"skills": (SkillCount(name="Do\u202ecker", jobs=2),)}), TODAY
    )

    assert page.skills is not None
    assert [row.label for row in page.skills.rows] == ["Docker"]


@pytest.mark.usefixtures("account")
async def test_before_the_first_application_the_page_leads_to_the_jobs(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        applications = (await client.get("/applications")).text
        page = (await client.get(PATH)).text

    assert f'href="{PATH}"' in applications
    assert "Nothing has been sent yet" in page
    assert "Look at jobs" in page


async def test_what_did_not_arrive_is_told_with_its_reason(
    app: RunningApp, database: Database, account: UUID
) -> None:
    await end(database, account, Ended(state="stopped"))
    await end(database, account, Ended(state="unconfirmed"))
    await end(database, account)
    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert "You have applied to 1 job so far." in page
    assert "a check that only a person can do" in page
    assert "did not say whether it arrived" in page


async def test_nobody_sees_it_without_signing_in(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.get(PATH)

    assert response.status_code == 303


async def test_the_counts_fit_every_screen(
    chromium: Browser, app: RunningApp, database: Database, account: UUID
) -> None:
    now = datetime.now(UTC)
    for number in range(6):
        of_lever = number % 3 == 0
        await end(
            database,
            account,
            Ended(
                platform="lever" if of_lever else "ashby",
                markets=("us", "india") if of_lever else ("us",),
                by_agent=of_lever,
                ended_at=now,
                asks=(DOCKER,) if of_lever else (),
            ),
        )
    await end(database, account, Ended(state="stopped"))
    await wants(database, account, "Gardener")
    await read_jobs(database, (DOCKER,), (DOCKER, WELDING), (WELDING,))
    page = await open_signed_in(chromium, app, PATH)

    assert await page.locator("section").count() == 6
    skills = page.get_by_role("region", name="Skills asked for most")
    assert await skills.get_by_role("listitem").all_inner_texts() == ["Docker\n2", "Welding\n2"]
    for width in (320, 768, 1440):
        await page.set_viewport_size({"width": width, "height": 800})
        for size in ("100%", "200%"):
            await page.evaluate("size => document.documentElement.style.fontSize = size", size)
            assert await page.evaluate(SIDEWAYS) == 0, (width, size)
            assert await page.evaluate(SMALL_TARGETS) == [], (width, size)
    await page.close()
