import logging

import httpx2
import pytest
from sqlalchemy import exc

from applywell.schemas.profile import (
    Market,
    Markets,
    SkippableKind,
    WorkEligibility,
)
from applywell.services.profile import read_work_eligibility_questions, save_user_fact
from applywell.web.routes import setup
from tests.web.conftest import EMAIL, RunningApp
from tests.web.markup import element, elements
from tests.web.test_account_isolation import OTHER_EMAIL
from tests.web.test_setup import marked, summary_links

PATH = "/setup/work-eligibility"
SKIP_PATH = "/setup/work-eligibility/skip"
QUESTIONS = ("india_authorized", "india_sponsorship", "us_authorized", "us_sponsorship")
ANSWERS = {
    "us_authorized": "no",
    "us_sponsorship": "no",
    "india_authorized": "yes",
    "india_sponsorship": "no",
}


async def choose(app: RunningApp, *markets: Market, email: str = EMAIL) -> None:
    await app.complete_basics(email)
    account_id = await app.create_account(email)
    value = Markets(markets=frozenset(markets))
    await save_user_fact(account_id, value, database=app.context.database)


async def saved(app: RunningApp, email: str = EMAIL) -> dict[str, tuple[bool, bool]]:
    account_id = await app.create_account(email)
    questions = await read_work_eligibility_questions(account_id, database=app.context.database)
    return {
        answer.kind: (answer.authorized, answer.needs_sponsorship) for answer in questions.answers
    }


async def skipped(app: RunningApp) -> frozenset[Market]:
    account_id = await app.create_account()
    questions = await read_work_eligibility_questions(account_id, database=app.context.database)
    return questions.skipped


async def send(
    client: httpx2.AsyncClient, token: str, answers: dict[str, str], path: str = PATH
) -> httpx2.Response:
    return await client.post(path, data={**answers, "csrf_token": token})


def inputs(page: str) -> list[str | None]:
    names = [item.attributes.get("name") for item in elements(page) if item.tag == "input"]
    return list(dict.fromkeys(name for name in names if name != "csrf_token"))


def checked(page: str) -> dict[str | None, str | None]:
    return {
        item.attributes.get("name"): item.attributes.get("value")
        for item in elements(page)
        if item.tag == "input" and "checked" in item.attributes
    }


def offers_to_skip(page: str) -> bool:
    return any(item.attributes.get("action") == SKIP_PATH for item in elements(page))


async def test_setup_leads_here_after_basics_and_counts_two_steps(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        first = (await client.get("/setup/basics")).text
        await choose(app, "us", "india")
        start = await client.get("/setup")
        page = await client.get(PATH)
        overview = await client.get("/")

    assert "step 1 of 2" in first
    assert (start.status_code, start.headers["location"]) == (303, PATH)
    assert "step 2 of 2" in page.text
    assert inputs(page.text) == list(QUESTIONS)
    assert checked(page.text) == {}
    assert offers_to_skip(page.text)
    assert overview.status_code == 200


async def test_only_the_chosen_countries_are_asked_about(app: RunningApp) -> None:
    await choose(app, "us")

    async with app.signed_in_client() as (client, _):
        page = (await client.get(PATH)).text

    assert inputs(page) == ["us_authorized", "us_sponsorship"]
    assert "India" not in page


async def test_saving_stores_each_answer_leads_home_and_shows_it_again(app: RunningApp) -> None:
    await choose(app, "us", "india")

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, ANSWERS)
        landed = await client.get(response.headers["location"])
        again = await send(client, token, ANSWERS)
        page = (await client.get(PATH)).text

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert again.status_code == 303
    assert landed.headers["location"] == "/"
    assert await saved(app) == {
        "work_eligibility_us": (False, False),
        "work_eligibility_india": (True, False),
    }
    assert checked(page) == ANSWERS
    assert not offers_to_skip(page)


async def test_a_missing_answer_is_shown_at_its_question_and_nothing_is_saved(
    app: RunningApp,
) -> None:
    await choose(app, "us", "india")
    given = {"us_authorized": "yes", "india_sponsorship": "no"}

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, given)

    assert response.status_code == 422
    assert marked(response.text, "autofocus") == ["error-summary"]
    assert summary_links(response.text) == ["#india_authorized", "#us_sponsorship"]
    for question in ("india_authorized", "us_sponsorship"):
        assert element(response.text, question).attributes["type"] == "radio"
        element(response.text, f"{question}-error")
    assert checked(response.text) == given
    assert await saved(app) == {}


@pytest.mark.parametrize(
    "changes",
    [{"us_authorized": "true"}, {"us_authorized": ""}, {"us_sponsorship": "perhaps"}],
)
async def test_a_tampered_value_never_becomes_an_answer(
    app: RunningApp, changes: dict[str, str]
) -> None:
    await choose(app, "us")

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, {**ANSWERS, "unknown": "yes", **changes})

    assert response.status_code == 422
    assert summary_links(response.text) == [f"#{name}" for name in changes]
    assert await saved(app) == {}


async def test_a_file_in_place_of_an_answer_is_refused(app: RunningApp) -> None:
    await choose(app, "us")

    async with app.signed_in_client() as (client, token):
        response = await client.post(
            PATH,
            data={"us_sponsorship": "no", "csrf_token": token},
            files={"us_authorized": ("answer.txt", b"yes")},
        )

    assert response.status_code == 422
    assert await saved(app) == {}


async def test_nothing_is_saved_for_a_country_no_longer_chosen(app: RunningApp) -> None:
    await choose(app, "us", "india")

    async with app.signed_in_client() as (client, token):
        await client.get(PATH)
        await choose(app, "india")
        response = await send(client, token, ANSWERS)

    assert response.status_code == 303
    assert await saved(app) == {"work_eligibility_india": (True, False)}


async def test_a_country_added_since_the_page_was_opened_is_asked_for(app: RunningApp) -> None:
    await choose(app, "india")

    async with app.signed_in_client() as (client, token):
        await client.get(PATH)
        await choose(app, "us", "india")
        response = await send(client, token, {"india_authorized": "yes", "india_sponsorship": "no"})

    assert response.status_code == 422
    assert summary_links(response.text) == ["#us_authorized", "#us_sponsorship"]
    assert await saved(app) == {}


async def test_skipping_saves_nothing_from_the_page_and_is_remembered(app: RunningApp) -> None:
    await choose(app, "us", "india")

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, ANSWERS, SKIP_PATH)
        twice = await send(client, token, {}, SKIP_PATH)
        landed = await client.get("/setup")
        page = await client.get(PATH)
    async with app.signed_in_client() as (client, _):
        later = await client.get("/setup")

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert twice.status_code == 303
    assert landed.headers["location"] == later.headers["location"] == "/"
    assert page.status_code == 200
    assert offers_to_skip(page.text)
    assert await saved(app) == {}
    assert await skipped(app) == {"us", "india"}


async def test_skipping_removes_no_saved_answer_and_skips_only_the_rest(app: RunningApp) -> None:
    await choose(app, "us")

    async with app.signed_in_client() as (client, token):
        await send(client, token, ANSWERS)
        await choose(app, "us", "india")
        await send(client, token, {}, SKIP_PATH)

    assert await saved(app) == {"work_eligibility_us": (False, False)}
    assert await skipped(app) == {"india"}


def offered(page: str, question: str) -> list[str | None]:
    return [
        item.attributes.get("value")
        for item in elements(page)
        if item.tag == "input" and item.attributes.get("name") == question
    ]


async def test_a_skipped_country_stands_at_answer_later_while_another_is_answered(
    app: RunningApp,
) -> None:
    await choose(app, "india")

    async with app.signed_in_client() as (client, token):
        await send(client, token, {}, SKIP_PATH)
        await choose(app, "us", "india")
        start = await client.get("/setup")
        page = (await client.get(PATH)).text
        half = await send(client, token, {**ANSWERS, "india_sponsorship": "later"})
        response = await send(
            client,
            token,
            {**ANSWERS, "india_authorized": "later", "india_sponsorship": "later"},
        )
        landed = await client.get("/setup")

    assert start.headers["location"] == PATH
    assert checked(page) == {"india_authorized": "later", "india_sponsorship": "later"}
    for question in QUESTIONS:
        assert offered(page, question) == ["yes", "no", "later"]
    assert half.status_code == 422
    assert summary_links(half.text) == ["#india_sponsorship"]
    assert response.status_code == 303
    assert landed.headers["location"] == "/"
    assert await saved(app) == {"work_eligibility_us": (False, False)}
    assert await skipped(app) == {"india"}


async def test_answer_later_on_a_first_visit_saves_the_answers_and_the_skip_together(
    app: RunningApp,
) -> None:
    await choose(app, "us", "india")
    given = {**ANSWERS, "india_authorized": "later", "india_sponsorship": "later"}

    async with app.signed_in_client() as (client, token):
        response = await send(client, token, given)
        landed = await client.get("/setup")
        page = (await client.get(PATH)).text

    assert response.status_code == 303
    assert landed.headers["location"] == "/"
    assert await saved(app) == {"work_eligibility_us": (False, False)}
    assert await skipped(app) == {"india"}
    assert offered(page, "us_authorized") == ["yes", "no"]
    assert offered(page, "india_authorized") == ["yes", "no", "later"]


async def test_answer_later_cannot_drop_a_saved_answer(app: RunningApp) -> None:
    await choose(app, "us")

    async with app.signed_in_client() as (client, token):
        await send(client, token, ANSWERS)
        response = await send(client, token, {"us_authorized": "later", "us_sponsorship": "later"})

    assert response.status_code == 422
    assert await saved(app) == {"work_eligibility_us": (False, False)}
    assert await skipped(app) == frozenset()


async def test_without_chosen_countries_every_way_in_leads_to_setup(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        responses = [
            await client.get(PATH),
            await send(client, token, ANSWERS),
            await send(client, token, {}, SKIP_PATH),
        ]

    assert [response.headers["location"] for response in responses] == ["/setup"] * 3
    assert [response.status_code for response in responses] == [303] * 3
    assert await saved(app) == {}
    await choose(app, "us", "india")
    assert await skipped(app) == frozenset()


@pytest.mark.parametrize("path", [PATH, SKIP_PATH])
async def test_both_actions_need_a_session_and_the_token(app: RunningApp, path: str) -> None:
    await choose(app, "us")

    async with app.client() as client:
        anonymous = await client.post(path, data=ANSWERS)
    async with app.signed_in_client() as (client, token):
        without_token = await client.post(path, data=ANSWERS)
        client.cookies.delete("applywell_session")
        client.cookies.set("applywell_session", "ended")
        ended = await send(client, token, ANSWERS, path)

    assert anonymous.headers["location"] == "/login"
    assert without_token.status_code == 403
    assert ended.headers["location"] == "/login?expired=1"
    assert await saved(app) == {}
    assert await skipped(app) == frozenset()


async def test_another_account_neither_sees_nor_changes_these_answers(app: RunningApp) -> None:
    await choose(app, "us", "india")
    await choose(app, "us", "india", email=OTHER_EMAIL)

    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, other_token),
    ):
        await send(client, token, ANSWERS)
        seen = (await other.get(PATH)).text
        borrowed = await send(other, token, ANSWERS)
        await send(other, other_token, {}, SKIP_PATH)

    assert checked(seen) == {}
    assert borrowed.status_code == 403
    assert len(await saved(app)) == 2
    assert await saved(app, OTHER_EMAIL) == {}
    assert await skipped(app) == frozenset()


async def test_no_answer_reaches_a_log_or_an_error_page(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    attempted: list[tuple[WorkEligibility, ...] | set[SkippableKind]] = []

    async def unavailable(_: object, values: tuple[WorkEligibility, ...], **__: object) -> None:
        attempted.append(values)
        raise exc.TimeoutError("QueuePool limit reached")

    await choose(app, "us")
    given = {"us_authorized": "yes", "us_sponsorship": "private-words"}
    with caplog.at_level(logging.DEBUG):
        async with app.signed_in_client() as (client, token):
            await send(client, token, given)
            monkeypatch.setattr(setup, "save_work_eligibility", unavailable)
            failed = await send(client, token, ANSWERS)

    assert attempted
    assert failed.status_code == 503
    for shown in (failed.text, caplog.text, repr(attempted)):
        assert "private-words" not in shown
        assert "needs_sponsorship" not in shown
        assert "us_authorized" not in shown
