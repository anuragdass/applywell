import logging
from uuid import UUID

import httpx2
import pytest
from sqlalchemy import exc

from applywell.db.connection import Database
from applywell.schemas.profile import JobPreferences
from applywell.services.profile import (
    read_job_preferences,
    should_ask_for_job_preferences,
    skip_questions,
)
from applywell.web.job_preferences_form import NO_ROLE
from applywell.web.routes import setup
from tests.web.conftest import EMAIL, RunningApp
from tests.web.markup import element, elements
from tests.web.test_account_isolation import OTHER_EMAIL
from tests.web.test_setup import marked, summary_links

PATH = "/setup/job-preferences"
SKIP_PATH = "/setup/job-preferences/skip"
ANSWERS: dict[str, object] = {
    "roles": "Glassblower\r\nBeekeeper",
    "levels": ["mid", "senior"],
    "companies_to_avoid": "Initech",
    "workplaces": ["remote", "hybrid"],
    "cities": "Nashik",
    "open_to_relocation": "yes",
}
PRIVATE = ("Glassblower", "Beekeeper", "Initech", "Nashik")


async def reach(app: RunningApp, email: str = EMAIL) -> None:
    await app.complete_basics(email)
    await app.skip_resume(email)
    account_id = await app.create_account(email)
    await skip_questions(account_id, {"work_eligibility_india"}, database=app.context.database)


async def saved(app: RunningApp, email: str = EMAIL) -> JobPreferences | None:
    account_id = await app.create_account(email)
    return await read_job_preferences(account_id, database=app.context.database)


async def send(
    client: httpx2.AsyncClient, token: str, path: str = PATH, **changes: object
) -> httpx2.Response:
    return await client.post(path, data={**ANSWERS, **changes, "csrf_token": token})


def checked(page: str) -> list[tuple[str | None, str | None]]:
    return [
        (item.attributes.get("name"), item.attributes.get("value"))
        for item in elements(page)
        if item.tag == "input" and "checked" in item.attributes
    ]


def typed(page: str, field: str) -> str:
    # The first line break of a textarea is added for the parser to drop.
    inside = page.split(f'id="{field}"', 1)[1].split(">", 1)[1]
    return inside.split("</textarea>", 1)[0].removeprefix("\n")


def offers_to_skip(page: str) -> bool:
    return any(item.attributes.get("action") == SKIP_PATH for item in elements(page))


def links_here(page: str) -> int:
    return sum(item.attributes.get("href") == PATH for item in elements(page))


async def test_setup_leads_here_last_and_to_the_overview_once_saved(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await reach(app)
        start = await client.get("/setup")
        page = (await client.get(PATH)).text
        response = await send(client, token)
        landed = await client.get("/setup")
        again = (await client.get(PATH)).text

    assert start.headers["location"] == PATH
    assert "step 4 of 4" in page
    assert checked(page) == []
    assert typed(page, "roles") == ""
    assert offers_to_skip(page)
    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert landed.headers["location"] == "/"
    assert typed(again, "roles") == "Glassblower\nBeekeeper"
    assert typed(again, "companies_to_avoid") == "Initech"
    assert typed(again, "cities") == "Nashik"
    assert checked(again) == [
        ("levels", "mid"),
        ("levels", "senior"),
        ("workplaces", "remote"),
        ("workplaces", "hybrid"),
        ("open_to_relocation", "yes"),
    ]
    assert not offers_to_skip(again)


async def test_saving_again_replaces_every_answer(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await send(client, token)
        await send(
            client,
            token,
            roles="Designer",
            levels=[],
            companies_to_avoid="",
            workplaces=["onsite"],
            cities="",
            open_to_relocation="no",
        )

    assert await saved(app) == JobPreferences(
        roles=("Designer",), workplaces=frozenset({"onsite"}), open_to_relocation=False
    )


async def test_a_refused_form_keeps_everything_typed_and_saves_nothing(app: RunningApp) -> None:
    roles = "\r\nBackend engineer\r\n\r\n<123>\r\n"

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, roles=roles, workplaces=[])

    assert response.status_code == 422
    assert marked(response.text, "autofocus") == ["error-summary"]
    assert summary_links(response.text) == ["#roles", "#workplaces"]
    assert "Line 4 of your roles, “\u2068&lt;123&gt;\u2069”, has no letters." in response.text
    assert typed(response.text, "roles") == "\r\nBackend engineer\r\n\r\n&lt;123&gt;\r\n"
    assert typed(response.text, "cities") == "Nashik"
    assert element(response.text, "roles").attributes["aria-invalid"] == "true"
    assert element(response.text, "roles").attributes["aria-describedby"] == (
        "roles-hint roles-error"
    )
    element(response.text, "workplaces-error")
    assert ("levels", "senior") in checked(response.text)
    assert offers_to_skip(response.text)
    assert await saved(app) is None


async def test_an_empty_post_is_answered_at_each_required_question(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post(PATH, data={"csrf_token": token})

    assert response.status_code == 422
    assert summary_links(response.text) == ["#roles", "#workplaces", "#open_to_relocation"]
    assert NO_ROLE in response.text
    assert await saved(app) is None


async def test_a_refused_change_leaves_the_saved_answers_and_offers_no_skip(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await send(client, token)
        before = await saved(app)
        response = await send(client, token, roles="")

    assert response.status_code == 422
    assert not offers_to_skip(response.text)
    assert await saved(app) == before


async def test_skipping_saves_nothing_is_remembered_and_leaves_a_way_back(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await reach(app)
        before = (await client.get("/")).text
        response = await send(client, token, SKIP_PATH)
        overview = (await client.get("/")).text
    async with app.signed_in_client() as (client, token):
        later = await client.get("/setup")
        page = (await client.get(PATH)).text
        await send(client, token)
        answered = (await client.get("/")).text

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert later.headers["location"] == "/"
    assert [links_here(shown) for shown in (before, overview, answered)] == [1, 1, 0]
    assert offers_to_skip(page)
    account_id = await app.create_account()
    assert not await should_ask_for_job_preferences(account_id, database=app.context.database)


async def test_the_overview_does_not_point_here_while_basics_are_missing(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, _):
        overview = (await client.get("/")).text

    assert links_here(overview) == 0


@pytest.mark.parametrize("path", [PATH, SKIP_PATH])
async def test_both_actions_need_a_session_and_the_token(app: RunningApp, path: str) -> None:
    await app.create_account()

    async with app.client() as client:
        anonymous = await client.post(path, data=ANSWERS)
    async with app.signed_in_client() as (client, token):
        without_token = await client.post(path, data=ANSWERS)
        client.cookies.delete("applywell_session")
        client.cookies.set("applywell_session", "ended")
        ended = await send(client, token, path)

    assert anonymous.headers["location"] == "/login"
    assert without_token.status_code == 403
    assert ended.headers["location"] == "/login?expired=1"
    assert await saved(app) is None
    account_id = await app.create_account()
    assert await should_ask_for_job_preferences(account_id, database=app.context.database)


async def test_another_account_neither_sees_nor_changes_these_preferences(
    app: RunningApp,
) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, other_token),
    ):
        await send(client, token)
        mine = await saved(app)
        seen = (await other.get(PATH)).text
        borrowed = await send(other, token, roles="Designer")
        await send(other, other_token, roles="Designer")

    assert not any(value in seen for value in PRIVATE)
    assert borrowed.status_code == 403
    assert await saved(app) == mine


async def test_no_preference_reaches_a_log_or_an_error_page(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    attempted: list[JobPreferences] = []

    async def unavailable(_: UUID, preferences: JobPreferences, *, database: Database) -> None:
        attempted.append(preferences)
        raise exc.TimeoutError("QueuePool limit reached")

    with caplog.at_level(logging.DEBUG):
        async with app.signed_in_client() as (client, token):
            refused = await send(client, token, roles="Glassblower\n20931", workplaces=[])
            monkeypatch.setattr(setup, "save_job_preferences", unavailable)
            failed = await send(client, token)

    assert "20931" in refused.text
    assert attempted
    assert failed.status_code == 503
    written = failed.text + caplog.text + repr(attempted)
    assert not any(value in written for value in (*PRIVATE, "20931"))
