import asyncio
import logging
from uuid import UUID

import httpx2
import pytest
from sqlalchemy import exc

from applywell.db.connection import Database
from applywell.schemas.profile import Basics, Fact, FullName, Phone, ProposedFact
from applywell.services.profile import (
    read_facts_including_unconfirmed,
    save_basics,
    save_user_fact,
)
from applywell.web.basics_form import CHOOSE_COUNTRY, CHOOSE_MARKET, CHOOSE_PHONE_CODE, MISSING
from applywell.web.routes import setup
from tests.proposed_facts import propose_facts
from tests.web.conftest import BASICS, EMAIL, RunningApp
from tests.web.markup import element, elements
from tests.web.test_account_isolation import OTHER_EMAIL, delete_account

PATH = "/setup/basics"
NOTICE = "Add your details"
TYPED = {
    "full_name": "Meera Inventedson",
    "country": "IN",
    "city": "Nashik",
    "phone_code": "IN",
    "phone": "98765 43210",
    "markets": ["us", "india"],
}
PERSONAL = ("Meera", "Inventedson", "Nashik", "98765", "9876543210")


async def submit(client: httpx2.AsyncClient, token: str, **changes: object) -> httpx2.Response:
    return await client.post(PATH, data={**TYPED, **changes, "csrf_token": token})


async def facts(app: RunningApp, email: str = EMAIL) -> tuple[Fact, ...]:
    account_id = await app.create_account(email)
    return await read_facts_including_unconfirmed(account_id, database=app.context.database)


def marked(page: str, attribute: str) -> list[str | None]:
    return [item.attributes.get("id") for item in elements(page) if attribute in item.attributes]


def chosen(page: str, select: str) -> list[str | None]:
    found: list[str | None] = []
    within = False
    for item in elements(page):
        if item.tag != "option":
            within = item.tag == "select" and item.attributes.get("id") == select
        elif within and "selected" in item.attributes:
            found.append(item.attributes["value"])
    return found


def summary_links(page: str) -> list[str | None]:
    return [
        item.attributes["href"]
        for item in elements(page)
        if item.tag == "a" and (item.attributes.get("href") or "").startswith("#")
    ][1:]


async def test_a_new_person_is_led_to_an_empty_form(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        overview = await client.get("/")
        start = await client.get("/setup")
        page = await client.get(PATH)

    assert NOTICE in overview.text
    assert (start.status_code, start.headers["location"]) == (303, PATH)
    assert page.status_code == 200
    assert EMAIL in page.text
    assert chosen(page.text, "country") == chosen(page.text, "phone_code") == []
    assert element(page.text, "contact-hint").tag == "p"
    assert element(page.text, "phone_code").attributes["data-follows"] == "country"
    assert marked(page.text, "checked") == []
    assert marked(page.text, "autofocus") == []
    for identifier, autocomplete in (
        ("full_name", "name"),
        ("country", "country"),
        ("city", "address-level2"),
        ("region", "address-level1"),
        ("phone_code", "tel-country-code"),
        ("phone", "tel"),
    ):
        assert element(page.text, identifier).attributes["autocomplete"] == autocomplete
    assert element(page.text, "phone").attributes["inputmode"] == "tel"


async def test_saving_stores_the_four_facts_and_leads_to_the_overview(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        saved = await submit(client, token)
        landed = await client.get(saved.headers["location"])
        overview = await client.get("/")
        form = (await client.get(PATH)).text

    assert (saved.status_code, saved.headers["location"]) == (303, "/setup")
    assert landed.headers["location"] == "/setup/resume"
    assert NOTICE not in overview.text
    assert element(form, "full_name").attributes["value"] == "Meera Inventedson"
    assert element(form, "city").attributes["value"] == "Nashik"
    assert element(form, "phone").attributes["value"] == "098765 43210"
    assert chosen(form, "country") == chosen(form, "phone_code") == ["IN"]
    assert marked(form, "checked") == ["markets", "markets-option-2"]
    stored = await facts(app)
    assert len(stored) == 4
    assert all(fact.source == "user" and fact.confirmed_at for fact in stored)


async def test_saving_what_the_form_shows_changes_no_fact(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await submit(client, token)
        before = await facts(app)
        again = await submit(client, token, phone="098765 43210")

    assert again.status_code == 303
    assert await facts(app) == before


async def test_a_state_can_be_added_later_and_is_shown_in_the_profile(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await submit(client, token)
        await submit(client, token, region="Maharashtra")
        form = (await client.get(PATH)).text
        profile = (await client.get("/profile")).text

    assert element(form, "region").attributes["value"] == "Maharashtra"
    assert "Nashik, Maharashtra, India" in profile
    assert len(await facts(app)) == 4


async def test_two_submits_at_once_save_once(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        responses = await asyncio.gather(*(submit(client, token) for _ in range(5)))

    assert [response.status_code for response in responses] == [303] * 5
    assert len(await facts(app)) == 4


async def test_two_different_forms_at_once_leave_the_facts_of_one_of_them(
    app: RunningApp,
) -> None:
    other = {
        "full_name": "Ravi Madeup",
        "country": "US",
        "city": "Denver",
        "phone_code": "US",
        "phone": "212 736 5000",
        "markets": ["us"],
    }
    async with app.signed_in_client() as (client, token):
        await submit(client, token)
        first = [fact.value for fact in await facts(app)]
        await submit(client, token, **other)
        second = [fact.value for fact in await facts(app)]
        for _ in range(10):
            responses = await asyncio.gather(
                *(submit(client, token, **changes) for changes in ({}, other) * 3)
            )
            assert [response.status_code for response in responses] == [303] * 6
            assert [fact.value for fact in await facts(app)] in (first, second)

    assert all(mine != theirs for mine, theirs in zip(first, second, strict=True))


@pytest.mark.parametrize(
    ("phone_code", "written", "stored"),
    [("IN", "90123 45678", "+919012345678"), ("US", "212 736 5000", "+12127365000")],
)
async def test_a_number_valid_in_two_countries_is_stored_with_the_chosen_code(
    app: RunningApp, phone_code: str, written: str, stored: str
) -> None:
    async with app.signed_in_client() as (client, token):
        await submit(client, token, phone_code=phone_code, phone=written)
        form = (await client.get(PATH)).text

    assert [fact.value.number for fact in await facts(app) if isinstance(fact.value, Phone)] == [
        stored
    ]
    assert chosen(form, "phone_code") == [phone_code]


async def test_a_number_typed_with_plus_shows_its_own_code_afterwards(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await submit(client, token, phone_code="US", phone="+91 98765 43210")
        form = (await client.get(PATH)).text

    assert chosen(form, "phone_code") == ["IN"]
    assert element(form, "phone").attributes["value"] == "098765 43210"


async def test_every_mistake_is_shown_with_what_was_typed_and_nothing_is_saved(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        refused = await submit(client, token, full_name="   ", city="Nashik", country="ZZ")
        empty = await client.post(PATH, data={"csrf_token": token})

    assert refused.status_code == empty.status_code == 422
    assert element(refused.text, "city").attributes["value"] == "Nashik"
    assert element(refused.text, "phone").attributes["value"] == "98765 43210"
    assert marked(refused.text, "checked") == ["markets", "markets-option-2"]
    assert marked(refused.text, "autofocus") == ["error-summary"]
    assert element(refused.text, "full_name").attributes["aria-describedby"] == "full_name-error"
    assert element(refused.text, "country").attributes["aria-invalid"] == "true"
    for message in (*MISSING.values(), CHOOSE_COUNTRY, CHOOSE_PHONE_CODE, CHOOSE_MARKET):
        assert message in empty.text
    assert element(empty.text, "markets").attributes["aria-invalid"] == "true"
    described = [item.attributes.get("aria-describedby") for item in elements(empty.text)]
    assert "markets-hint markets-error" in described
    assert "Nothing from this page has been saved." in empty.text
    assert summary_links(empty.text) == [
        "#full_name",
        "#country",
        "#city",
        "#phone_code",
        "#phone",
        "#markets",
    ]
    assert "Input should" not in empty.text
    assert await facts(app) == ()


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"country": ""}, "country"),
        ({"phone_code": ""}, "phone_code"),
        ({"phone": ""}, "phone"),
        ({"markets": []}, "markets"),
    ],
)
async def test_a_single_problem_is_counted_and_linked(
    app: RunningApp, changes: dict[str, object], field: str
) -> None:
    async with app.signed_in_client() as (client, token):
        refused = await submit(client, token, **changes)

    assert marked(refused.text, "autofocus") == ["error-summary"]
    assert "1 thing to correct" in refused.text
    assert summary_links(refused.text) == [f"#{field}"]
    assert element(refused.text, field).attributes["aria-invalid"] == "true"


async def test_facts_saved_earlier_are_kept_and_setup_resumes(app: RunningApp) -> None:
    account_id = await app.create_account()
    name = FullName(name="Meera Inventedson")
    await save_user_fact(account_id, name, database=app.context.database)

    async with app.signed_in_client() as (client, _):
        start = await client.get("/setup")
        form = (await client.get(PATH)).text
        overview = (await client.get("/")).text

    assert start.headers["location"] == PATH
    assert element(form, "full_name").attributes["value"] == name.name
    assert NOTICE in overview


async def test_a_proposal_from_a_resume_neither_completes_basics_nor_fills_the_form(
    app: RunningApp,
) -> None:
    account_id = await app.create_account()
    values = (BASICS.full_name, BASICS.residence, BASICS.phone, BASICS.markets)
    await propose_facts(
        account_id,
        [ProposedFact(value=value, evidence="Invented quote") for value in values],
        database=app.context.database,
    )

    async with app.signed_in_client() as (client, _):
        start = await client.get("/setup")
        form = (await client.get(PATH)).text

    assert start.headers["location"] == PATH
    assert "value" not in element(form, "full_name").attributes
    assert chosen(form, "country") == []


async def test_another_account_neither_sees_nor_changes_these_facts(app: RunningApp) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, other_token),
    ):
        await submit(client, token)
        mine = await facts(app)
        seen = (await other.get(PATH)).text
        borrowed = await submit(other, token, full_name="Someone Else")
        await submit(other, other_token, full_name="Ravi Madeup", city="Surat")

    assert not any(value in seen for value in PERSONAL)
    assert borrowed.status_code == 403
    assert await facts(app) == mine
    assert len(await facts(app, OTHER_EMAIL)) == 4


async def test_saving_needs_a_session_and_the_token(app: RunningApp) -> None:
    async with app.client() as client:
        anonymous = await client.post(PATH, data=TYPED)
    async with app.signed_in_client() as (client, _):
        without_token = await client.post(PATH, data=TYPED)

    assert anonymous.headers["location"] == "/login"
    assert without_token.status_code == 403
    assert await facts(app) == ()


async def test_a_session_that_ends_while_the_form_is_open_saves_nothing(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        client.cookies.delete("applywell_session")
        client.cookies.set("applywell_session", "ended")
        response = await submit(client, token)

    assert response.headers["location"] == "/login?expired=1"
    assert await facts(app) == ()


async def test_an_account_deleted_during_the_save_is_asked_to_sign_in(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def delete_then_save(account_id: UUID, basics: Basics, *, database: Database) -> None:
        await delete_account(database, EMAIL)
        await save_basics(account_id, basics, database=database)

    monkeypatch.setattr(setup, "save_basics", delete_then_save)
    async with app.signed_in_client() as (client, token):
        response = await submit(client, token)

    assert (response.status_code, response.headers["location"]) == (303, "/login?expired=1")


async def test_no_personal_detail_reaches_a_log_or_an_error_page(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def unavailable(*_: object, **__: object) -> None:
        raise exc.TimeoutError("QueuePool limit reached")

    with caplog.at_level(logging.DEBUG):
        async with app.signed_in_client() as (client, token):
            await submit(client, token, markets=[])
            await submit(client, token)
            monkeypatch.setattr(setup, "save_basics", unavailable)
            failed = await submit(client, token)

    assert failed.status_code == 503
    assert not any(value in failed.text + caplog.text for value in PERSONAL)
