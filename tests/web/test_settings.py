import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx2
import pytest
from argon2.exceptions import HashingError, VerificationError
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from applywell.config import Settings
from applywell.db.account_sessions import is_live_session
from applywell.db.connection import Database
from applywell.services import accounts
from applywell.services.passwords import PasswordHashingUnavailableError
from applywell.services.rate_limit import AttemptLimits, AttemptLimitsUnavailableError
from tests.account_steps import store_hash
from tests.conftest import eventually, expire_sessions
from tests.hashing import watch_hashing
from tests.push_service import Browser
from tests.web.conftest import EMAIL, PASSWORD, RunningApp, csrf_token, running_app, submit
from tests.web.markup import element, elements
from tests.web.test_alerts import endpoints, turn_on

NEW_PASSWORD = "seven lanterns over the harbour"
WRONG_PASSWORD = "not the password"
OTHER_EMAIL = "other@example.com"
WRONG = "That is not your current password. Try again."
UNCHANGED = "This is your password now. To change it, choose a different one."
NOT_CHANGED = "Your password was not changed. Try again in a moment."

type Signed = tuple[httpx2.AsyncClient, str]


@pytest.fixture
async def signed_in(app: RunningApp) -> AsyncGenerator[Signed]:
    async with app.signed_in_client() as signed:
        yield signed


async def change(
    signed_in: Signed, current: str = PASSWORD, new: str = NEW_PASSWORD
) -> httpx2.Response:
    client, token = signed_in
    fields = {"csrf_token": token, "current_password": current, "new_password": new}
    return await client.post("/settings/password", data=fields)


async def sign_out_elsewhere(signed_in: Signed) -> httpx2.Response:
    client, token = signed_in
    return await client.post("/settings/sign-out-elsewhere", data={"csrf_token": token})


def token_of(client: httpx2.AsyncClient) -> SecretStr:
    return SecretStr(client.cookies["applywell_session"])


async def can_open(app: RunningApp, token: SecretStr) -> bool:
    return await app.context.accounts.find_session(token) is not None


@asynccontextmanager
async def watching(app: RunningApp, token: SecretStr) -> AsyncGenerator[asyncio.Task[None]]:
    async def watch() -> None:
        async with app.client() as client:
            client.cookies.set("applywell_session", token.get_secret_value())
            headers = {"Accept": "text/event-stream"}
            async with client.stream("GET", "/events", headers=headers) as response:
                async for _ in response.aiter_bytes():
                    pass

    before = app.context.broker.subscriber_count
    watched = asyncio.create_task(watch())

    async def opened() -> bool:
        return app.context.broker.subscriber_count == before + 1

    await eventually(opened)
    try:
        yield watched
    finally:
        watched.cancel()
        await asyncio.gather(watched, return_exceptions=True)


async def test_a_changed_password_is_the_only_one_that_signs_in(
    app: RunningApp, signed_in: Signed, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    changed = await change(signed_in)

    assert (changed.status_code, changed.headers["location"]) == (303, "/settings?done=password")
    page = await signed_in[0].get("/settings?done=password")
    assert "Your password is changed." in page.text
    assert (await submit(app)).status_code == 422
    assert (await submit(app, password=NEW_PASSWORD)).status_code == 303
    assert PASSWORD not in caplog.text
    assert NEW_PASSWORD not in caplog.text


@pytest.mark.parametrize("act", [change, sign_out_elsewhere])
async def test_everything_open_elsewhere_ends_and_this_browser_goes_on(
    app: RunningApp, signed_in: Signed, act: Callable[[Signed], Awaitable[httpx2.Response]]
) -> None:
    client, token = signed_in
    here, elsewhere = Browser(), Browser(endpoint="https://fcm.googleapis.com/fcm/send/elsewhere")
    await turn_on(app, client, token, here)
    async with app.signed_in_client() as (other_client, other_token):
        await turn_on(app, other_client, other_token, elsewhere)
    mine = token_of(client)
    other = (await app.new_session()).token
    stranger = (await app.new_session(OTHER_EMAIL)).token

    async with (
        watching(app, mine) as watched_here,
        watching(app, other) as watched_elsewhere,
        watching(app, stranger) as watched_by_a_stranger,
    ):
        response = await act(signed_in)
        await asyncio.wait_for(watched_elsewhere, 5)

        assert response.status_code == 303
        assert not watched_here.done()
        assert not watched_by_a_stranger.done()

    assert await can_open(app, mine)
    assert not await can_open(app, other)
    assert await can_open(app, stranger)
    assert await endpoints(app.context.database) == [here.endpoint]


async def test_signing_out_elsewhere_says_so_and_keeps_the_password(
    app: RunningApp, signed_in: Signed
) -> None:
    response = await sign_out_elsewhere(signed_in)

    assert response.headers["location"] == "/settings?done=signed-out"
    page = await signed_in[0].get("/settings?done=signed-out")
    assert "You are signed out everywhere else." in page.text
    assert (await submit(app)).status_code == 303


@pytest.mark.parametrize(
    ("current", "new", "refusal"),
    [
        ("", NEW_PASSWORD, ("current_password", "Enter your current password.")),
        (WRONG_PASSWORD, NEW_PASSWORD, ("current_password", WRONG)),
        (PASSWORD, "", ("new_password", "Choose a password.")),
        (PASSWORD, "short", ("new_password", "Use at least 12 characters.")),
        (PASSWORD, EMAIL, ("new_password", "Do not build the password from your email address.")),
        (PASSWORD, PASSWORD, ("new_password", UNCHANGED)),
    ],
)
async def test_a_refusal_is_told_at_its_field_and_shows_no_password(
    app: RunningApp, signed_in: Signed, current: str, new: str, refusal: tuple[str, str]
) -> None:
    field, message = refusal

    refused = await change(signed_in, current, new)

    assert refused.status_code == 422
    assert message in refused.text
    wrong = element(refused.text, field).attributes
    assert wrong["aria-invalid"] == "true"
    assert "autofocus" in wrong
    for name in ("current_password", "new_password"):
        assert "value" not in element(refused.text, name).attributes
    assert (await submit(app)).status_code == 303


async def test_two_refused_fields_are_listed_together(signed_in: Signed) -> None:
    refused = await change(signed_in, "", "short")

    assert refused.status_code == 422
    assert "Your password has not been changed yet." in refused.text
    for field in ("current_password", "new_password"):
        assert f'href="#{field}"' in refused.text


async def test_a_form_sent_twice_does_not_call_the_password_wrong(signed_in: Signed) -> None:
    await change(signed_in)

    again = await change(signed_in)

    assert again.status_code == 422
    assert UNCHANGED in again.text
    assert WRONG not in again.text


@pytest.fixture
async def strict_app(
    app_settings: Callable[..., Settings], database: Database
) -> AsyncGenerator[RunningApp]:
    async with running_app(app_settings(password_change_max_attempts=2)) as app:
        yield app


async def test_wrong_current_passwords_are_limited_without_touching_sign_in(
    strict_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with strict_app.signed_in_client() as signed_in:
        guesses = [(await change(signed_in, WRONG_PASSWORD)).status_code for _ in range(2)]
        work: list[str] = []
        with monkeypatch.context() as watched:
            watch_hashing(watched, work.append)
            refused = await change(signed_in)
        async with strict_app.signed_in_client(OTHER_EMAIL) as another:
            of_another = await change(another)

    assert guesses == [422, 422]
    assert refused.status_code == 429
    assert "Try again in 15 minutes." in refused.text
    assert 0 < int(refused.headers["retry-after"]) <= 900
    assert work == []
    assert of_another.status_code == 303
    assert (await submit(strict_app)).status_code == 303


async def test_mistakes_before_a_change_are_forgotten_and_other_refusals_never_count(
    strict_app: RunningApp,
) -> None:
    async with strict_app.signed_in_client() as signed_in:
        for _ in range(3):
            await change(signed_in, PASSWORD, "short")
            await change(signed_in, "", NEW_PASSWORD)
        await change(signed_in, WRONG_PASSWORD)
        await change(signed_in, PASSWORD, PASSWORD)
        await change(signed_in, WRONG_PASSWORD)
        changed = await change(signed_in)
        after = [
            (await change(signed_in, WRONG_PASSWORD, "another long password")).status_code
            for _ in range(3)
        ]

    assert changed.status_code == 303
    assert after == [422, 422, 429]


async def test_a_change_that_could_not_be_checked_is_not_counted(
    strict_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    def out_of_memory(work: str) -> None:
        if work == "hash":
            raise HashingError("Memory allocation error")
        raise VerificationError("Memory allocation error")

    async with strict_app.signed_in_client() as signed_in:
        with monkeypatch.context() as hashing_away:
            watch_hashing(hashing_away, out_of_memory)
            unchecked = [await change(signed_in) for _ in range(3)]
        changed = await change(signed_in)

    assert [response.status_code for response in unchecked] == [503, 503, 503]
    assert NOT_CHANGED in unchecked[0].text
    assert changed.status_code == 303


async def test_a_change_the_database_did_not_take_is_not_counted(
    strict_app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unreachable(*_: object, **__: object) -> bool:
        raise OperationalError("UPDATE", {}, ConnectionError())

    async with strict_app.signed_in_client() as signed_in:
        with monkeypatch.context() as database_away:
            database_away.setattr(accounts, "replace_password_hash", unreachable)
            failed = [(await change(signed_in)).status_code for _ in range(3)]
        changed = await change(signed_in)

    assert failed == [503, 503, 503]
    assert changed.status_code == 303


async def test_saved_details_that_cannot_be_read_are_named(
    strict_app: RunningApp,
) -> None:
    account_id = await strict_app.create_account()
    async with strict_app.signed_in_client() as signed_in:
        await store_hash(strict_app.context.database, account_id, "unreadable")
        failed = [await change(signed_in) for _ in range(3)]

    assert [response.status_code for response in failed] == [500, 500, 500]
    assert "cannot be read." in failed[0].text


async def test_nothing_is_changed_uncounted(
    app_settings: Callable[..., Settings], database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    async with running_app(app_settings(redis_port=1)) as app, app.client() as client:
        session = await app.new_session()
        client.cookies.set("applywell_session", session.token.get_secret_value())
        token = csrf_token((await client.get("/settings")).text)
        refused = await change((client, token))
        unchanged = await app.context.accounts.find_session(session.token)

    assert refused.status_code == 503
    assert NOT_CHANGED in refused.text
    assert unchanged
    assert "it could not be counted" in caplog.text


@pytest.mark.parametrize("failing", ["forgive", "withdraw"])
async def test_a_count_that_stays_does_not_change_the_answer(
    app: RunningApp,
    signed_in: Signed,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failing: str,
) -> None:
    async def unreachable(*_: object) -> None:
        raise AttemptLimitsUnavailableError("ConnectionError")

    async def busy(_: object) -> None:
        raise PasswordHashingUnavailableError

    monkeypatch.setattr(AttemptLimits, failing, unreachable)
    if failing == "withdraw":
        monkeypatch.setattr(accounts, "hash_password", busy)

    response = await change(signed_in)

    assert response.status_code == (303 if failing == "forgive" else 503)
    assert "A password change stays counted (ConnectionError)" in caplog.text


@pytest.mark.parametrize("act", [change, sign_out_elsewhere])
async def test_a_session_that_ends_meanwhile_leads_to_sign_in(
    app: RunningApp,
    signed_in: Signed,
    monkeypatch: pytest.MonkeyPatch,
    act: Callable[[Signed], Awaitable[httpx2.Response]],
) -> None:
    async def ended_first(*args: object) -> bool:
        await expire_sessions(app.context.database)
        monkeypatch.setattr(accounts, "is_live_session", is_live_session)
        return False

    monkeypatch.setattr(accounts, "is_live_session", ended_first)

    response = await act(signed_in)

    assert (response.status_code, response.headers["location"]) == (303, "/login?expired=1")


@pytest.mark.parametrize("path", ["/settings/password", "/settings/sign-out-elsewhere"])
async def test_opening_a_page_changes_nothing_and_a_press_needs_its_token(
    app: RunningApp, signed_in: Signed, path: str
) -> None:
    other = (await app.new_session()).token

    opened = await signed_in[0].get(path)
    unproven = await signed_in[0].post(path)

    assert opened.status_code == 200
    assert unproven.status_code == 403
    assert await can_open(app, other)


async def test_the_list_says_how_everything_stands_and_leads_there(signed_in: Signed) -> None:
    client, _ = signed_in
    page = (await client.get("/settings")).text

    links = {
        item.attributes["href"]
        for item in elements(page)
        if item.tag == "a" and item.attributes.get("class") == "setting"
    }
    assert links == {
        "/settings/autopilot",
        "/settings/mailbox",
        "/settings/alerts",
        "/settings/email",
        "/settings/password",
        "/settings/sign-out-elsewhere",
    }
    for said in ("Not available yet: 0 of 10 sent", "Your mailbox is not connected", EMAIL):
        assert said in page
    for path in links:
        assert (await client.get(path or "")).status_code == 200


async def test_the_list_follows_what_is_turned_on(app: RunningApp, signed_in: Signed) -> None:
    client, token = signed_in
    before = (await client.get("/settings")).text
    await turn_on(app, client, token, Browser())
    after = (await client.get("/settings")).text

    assert "On in this browser" not in before
    assert "On in this browser" in after


async def test_an_unknown_outcome_in_the_address_says_nothing(signed_in: Signed) -> None:
    page = await signed_in[0].get("/settings?done=anything")

    assert page.status_code == 200
    assert 'class="notice notice--info" role="status"' not in page.text
