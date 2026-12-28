import asyncio
import logging
from collections.abc import Callable
from datetime import timedelta

import httpx2
import pytest
from sqlalchemy import func, select, text

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, AccountSessionRecord
from applywell.schemas.accounts import PasswordProblem
from applywell.services.password_rules import MIN_NEW_PASSWORD_LENGTH
from applywell.services.passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordHashingUnavailableError,
)
from applywell.web.new_password import PASSWORD_PROBLEM_MESSAGES
from tests.conftest import expire_sessions
from tests.hashing import watch_hashing
from tests.web.conftest import (
    EMAIL,
    PASSWORD,
    RunningApp,
    csrf_token,
    running_app,
    submit,
    submit_access_form,
)
from tests.web.markup import element, elements

WRONG = "That email address or password is not right"


async def form_token(client: httpx2.AsyncClient) -> str:
    return csrf_token((await client.get("/login")).text)


async def count(database: Database, column: type[AccountRecord | AccountSessionRecord]) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(column.id))) or 0


async def test_with_no_account_every_way_in_leads_to_sign_up(app: RunningApp) -> None:
    async with app.client() as client:
        front = await client.get("/", follow_redirects=True)
        login = await client.get("/login?expired=1")

    assert front.url.path == "/signup"
    assert "Create your account" in front.text
    assert (login.status_code, login.headers["location"]) == (303, "/signup")


async def test_signing_up_creates_the_account_and_signs_the_person_in(
    app: RunningApp, database: Database
) -> None:
    async with app.client() as client:
        token = csrf_token((await client.get("/signup")).text)
        response = await submit_access_form(client, token, "/signup", " Person@Example.COM ")
        overview = await client.get("/")
        client.cookies.delete("applywell_session")
        again = await submit_access_form(client, await form_token(client))

    assert (response.status_code, response.headers["location"]) == (303, "/setup")
    assert overview.status_code == 200
    assert "Sign out" in overview.text
    assert again.headers["location"] == "/setup"
    assert await count(database, AccountRecord) == 1
    assert await count(database, AccountSessionRecord) == 2


async def test_with_an_account_sign_up_creates_nothing_and_costs_no_hash(
    first_account_app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = first_account_app
    async with app.client() as client:
        token = csrf_token((await client.get("/signup")).text)
        await app.create_account()
        work: list[str] = []
        watch_hashing(monkeypatch, work.append)
        refused = await submit_access_form(client, token, "/signup", "second@example.com")
        shown = await client.get("/signup")

    assert (refused.status_code, shown.status_code) == (409, 200)
    for page in (refused.text, shown.text):
        assert "An account already exists" in page
        assert "If you have one, sign in with it." in page
        assert [item for item in elements(page) if item.attributes.get("href") == "/login"]
        assert not [item for item in elements(page) if item.tag == "form"]
    assert work == []
    assert await count(database, AccountRecord) == 1


async def test_two_sign_ups_at_once_create_one_account(
    first_account_app: RunningApp, database: Database
) -> None:
    app = first_account_app
    responses = await asyncio.gather(
        submit(app, "/signup", "first@example.com"),
        submit(app, "/signup", "second@example.com"),
    )

    assert sorted(response.status_code for response in responses) == [303, 409]
    assert await count(database, AccountRecord) == 1


def links_to(page: str, path: str) -> bool:
    return any(item.attributes.get("href") == path for item in elements(page))


async def test_with_open_sign_up_a_second_person_joins_from_the_sign_in_page(
    app: RunningApp, database: Database
) -> None:
    async with app.client() as client:
        first = (await client.get("/signup")).text
    await app.create_account()
    async with app.client() as client:
        login = (await client.get("/login")).text
        second = await client.get("/signup")
    joined = await submit(app, "/signup", "second@example.com")

    assert not links_to(first, "/login")
    assert links_to(login, "/signup")
    assert second.status_code == 200
    assert "Create your account" in second.text
    assert links_to(second.text, "/login")
    assert (joined.status_code, joined.headers["location"]) == (303, "/setup")
    assert await count(database, AccountRecord) == 2


async def test_with_first_account_sign_up_the_sign_in_page_offers_no_new_account(
    first_account_app: RunningApp,
) -> None:
    await first_account_app.create_account()
    async with first_account_app.client() as client:
        shown = (await client.get("/login")).text
    refused = await submit(first_account_app, password="not the password")

    for page in (shown, refused.text):
        assert not links_to(page, "/signup")


async def test_an_address_that_is_taken_is_said_at_the_email_field(
    app: RunningApp, database: Database
) -> None:
    await app.create_account()

    response = await submit(app, "/signup", EMAIL.upper(), "another lantern phrase")

    assert response.status_code == 422
    field = element(response.text, "email").attributes
    assert field["value"] == EMAIL.upper()
    assert field["aria-invalid"] == "true"
    assert field["aria-describedby"] == "email-error"
    assert "already exists. Sign in instead." in response.text
    assert links_to(response.text, "/login")
    assert "applywell_session" not in response.headers.get("set-cookie", "")
    assert await count(database, AccountRecord) == 1


async def test_sign_in_never_says_whether_an_account_exists(app: RunningApp) -> None:
    await app.create_account()

    wrong = await submit(app, password="not the password")
    unknown = await submit(app, email="nobody@example.com")

    for response in (wrong, unknown):
        assert response.status_code == 422
        assert WRONG in response.text
        assert "already exists" not in response.text


async def test_probing_for_taken_addresses_is_limited_before_anything_is_hashed(
    app_settings: Callable[..., Settings], database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_app(app_settings(sign_up_max_attempts=1)) as app:
        await app.create_account()
        taken = await submit(app, "/signup")
        work: list[str] = []
        watch_hashing(monkeypatch, work.append)
        limited = await submit(app, "/signup")

    assert (taken.status_code, limited.status_code) == (422, 429)
    assert links_to(limited.text, "/login")
    assert work == []


async def test_the_same_address_signing_up_twice_at_once_gets_one_account(
    app: RunningApp, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="applywell"):
        responses = await asyncio.gather(submit(app, "/signup"), submit(app, "/signup"))

    assert sorted(response.status_code for response in responses) == [303, 422]
    [refused] = [response for response in responses if response.status_code == 422]
    assert "already exists" in refused.text
    assert links_to(refused.text, "/login")
    assert await count(database, AccountRecord) == 1
    assert EMAIL not in caplog.text


async def test_a_sign_up_sent_while_signed_in_creates_nothing(
    app: RunningApp, database: Database
) -> None:
    async with app.client() as client:
        left_open = csrf_token((await client.get("/signup")).text)
        await app.create_account()
        await submit_access_form(client, await form_token(client))

        refused = await submit_access_form(client, left_open, "/signup", "second@example.com")
        landed = await client.get(refused.headers["location"])

    assert (refused.status_code, refused.headers["location"]) == (303, "/signup?retry=1")
    assert landed.headers["location"] == "/"
    assert await count(database, AccountRecord) == 1


async def test_a_page_left_open_while_sign_up_is_closed_creates_nothing(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(sign_up="open")) as app:
        await app.create_account()
        async with app.client() as client:
            token = csrf_token((await client.get("/signup")).text)
            cookies = dict(client.cookies)
    async with (
        running_app(app_settings(sign_up="first_account"), port=app.port) as closed,
        closed.client() as client,
    ):
        client.cookies.update(cookies)
        refused = await submit_access_form(client, token, "/signup", "second@example.com")

    assert refused.status_code == 409
    assert "New accounts cannot be created here." in refused.text
    assert await count(database, AccountRecord) == 1


async def test_production_refuses_a_second_sign_up(
    production_settings: Settings, database: Database
) -> None:
    async with running_app(production_settings) as app:
        await app.create_account()
        async with app.client() as client:
            login = (await client.get("/login")).text
            shown = (await client.get("/signup")).text

    assert not links_to(login, "/signup")
    assert "An account already exists" in shown


@pytest.mark.parametrize("problem", list(PasswordProblem))
def test_every_password_problem_has_plain_wording(problem: PasswordProblem) -> None:
    message = PASSWORD_PROBLEM_MESSAGES[problem]

    assert message.endswith(".")
    assert problem.value not in message


@pytest.mark.parametrize(
    ("password", "problems"),
    [
        ("kq7#z", [PasswordProblem.TOO_SHORT]),
        (
            "person7381",
            [PasswordProblem.TOO_SHORT, PasswordProblem.MATCHES_EMAIL],
        ),
        (
            "aaaaaaa",
            [PasswordProblem.TOO_SHORT, PasswordProblem.COMMON],
        ),
        ("z" * (MAX_PASSWORD_LENGTH + 1), [PasswordProblem.TOO_LONG]),
    ],
)
async def test_a_refused_password_is_explained_next_to_its_field(
    app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    password: str,
    problems: list[PasswordProblem],
) -> None:
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    response = await submit(app, "/signup", password=password)

    assert response.status_code == 422
    for problem in PasswordProblem:
        assert (PASSWORD_PROBLEM_MESSAGES[problem] in response.text) is (problem in problems)
    field = element(response.text, "password").attributes
    assert field["aria-invalid"] == "true"
    assert field["aria-describedby"] == "password-hint password-error"
    assert "value" not in field
    assert element(response.text, "email").attributes["value"] == EMAIL
    assert password not in response.text
    assert work == []
    assert await count(database, AccountRecord) == 0


async def test_the_minimum_length_shown_is_the_one_enforced(app: RunningApp) -> None:
    async with app.client() as client:
        page = (await client.get("/signup")).text
    short = await submit(app, "/signup", password="k7#q9z!m2v&x4w"[: MIN_NEW_PASSWORD_LENGTH - 1])

    assert f"At least {MIN_NEW_PASSWORD_LENGTH} characters." in page
    assert f"Use at least {MIN_NEW_PASSWORD_LENGTH} characters." in short.text


@pytest.mark.parametrize(
    "email",
    [
        "not-an-address",
        "person@",
        "Person <person@example.com>",
        "a" * 250 + "@example.com",
    ],
)
async def test_sign_up_needs_an_email_address(
    app: RunningApp, database: Database, email: str
) -> None:
    response = await submit(app, "/signup", email, "short")

    assert response.status_code == 422
    field = element(response.text, "email").attributes
    assert field["value"] == email
    assert field["aria-describedby"] == "email-error"
    assert "Enter a full email address" in response.text
    assert PASSWORD_PROBLEM_MESSAGES[PasswordProblem.TOO_SHORT] in response.text
    assert await count(database, AccountRecord) == 0


async def test_an_international_address_can_sign_up_and_sign_in(app: RunningApp) -> None:
    email = "J\u00f6rg.M\u00fcller@b\u00fccher.example.com"

    signed_up = await submit(app, "/signup", email)
    signed_in = await submit(app, "/login", email)

    assert (signed_up.status_code, signed_in.status_code) == (303, 303)


@pytest.mark.parametrize("path", ["/signup", "/login"])
async def test_empty_fields_are_named(app: RunningApp, path: str) -> None:
    if path == "/login":
        await app.create_account()
    response = await submit(app, path, "  ", "")

    assert response.status_code == 422
    assert "Enter your email address." in response.text
    assert element(response.text, "password").attributes["aria-invalid"] == "true"
    assert element(response.text, "email").attributes["aria-invalid"] == "true"


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("nobody@example.com", PASSWORD),
        (EMAIL, "not the password at all"),
    ],
)
async def test_wrong_email_and_wrong_password_look_and_cost_the_same(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, email: str, password: str
) -> None:
    await app.create_account()
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    response = await submit(app, "/login", email, password)

    assert response.status_code == 422
    assert WRONG in response.text
    assert len(work) == 1
    assert element(response.text, "email").attributes["value"] == email
    assert "value" not in element(response.text, "password").attributes
    assert password not in response.text
    assert "applywell_session" not in response.headers.get("set-cookie", "")


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("no-at-sign", PASSWORD),
        ("a" * 300 + "@example.com", PASSWORD),
        ("per\x07son@example.com", PASSWORD),
        (EMAIL, "x" * (MAX_PASSWORD_LENGTH + 1)),
    ],
    ids=["shapeless", "long-email", "control-character", "long-password"],
)
async def test_unusable_sign_in_input_is_just_wrong(
    app: RunningApp, email: str, password: str
) -> None:
    await app.create_account()

    response = await submit(app, "/login", email, password)

    assert response.status_code == 422
    assert WRONG in response.text


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_attempts_are_limited_before_anything_is_hashed(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    if path == "/login":
        await app.create_account()
        allowed, minutes = app.settings.login_max_attempts, 5
    else:
        allowed, minutes = app.settings.sign_up_max_attempts, 60
        await app.create_account()
    for _ in range(allowed):
        counted = await submit(app, path, password="not the password")
        assert counted.status_code == 422
    work: list[str] = []
    watch_hashing(monkeypatch, work.append)

    response = await submit(app, path)

    assert response.status_code == 429
    assert f"Too many attempts. Try again in {minutes} minutes." in response.text
    assert int(response.headers["retry-after"]) > 0
    assert element(response.text, "email").attributes["value"] == EMAIL
    assert work == []


async def test_a_refused_new_password_does_not_use_up_an_attempt(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(sign_up_max_attempts=1)) as app:
        weak = await submit(app, "/signup", password="short")
        accepted = await submit(app, "/signup")

    assert (weak.status_code, accepted.status_code) == (422, 303)


async def test_signing_in_clears_the_count_of_attempts(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(login_max_attempts=2)) as app:
        await app.create_account()
        statuses = [
            (await submit(app, password=attempt)).status_code
            for attempt in ("not the password", PASSWORD, "not the password", PASSWORD)
        ]

    assert statuses == [422, 303, 422, 303]


async def test_an_unreadable_stored_hash_is_explained_and_logged_without_personal_data(
    app: RunningApp, database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    await app.create_account()
    async with database.unit_of_work() as session:
        await session.execute(
            text("UPDATE password_credentials SET password_hash = '$argon2id$damaged'")
        )

    response = await submit(app)

    assert response.status_code == 500
    assert "Sign-in is not working" in response.text
    assert element(response.text, "email").attributes["value"] == EMAIL
    assert "a stored password hash is not readable" in caplog.text
    for secret in (EMAIL, PASSWORD, "argon2id$damaged"):
        assert secret not in caplog.text
    assert PASSWORD not in response.text


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_hashing_that_cannot_run_asks_to_try_again(
    app: RunningApp,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
) -> None:
    if path == "/login":
        await app.create_account()

    async def unavailable(*_: object) -> None:
        raise PasswordHashingUnavailableError("the password could not be hashed")

    monkeypatch.setattr("applywell.services.accounts.hash_password", unavailable)
    monkeypatch.setattr("applywell.services.accounts.verify_password", unavailable)

    response = await submit(app, path)

    assert response.status_code == 503
    assert "Try again in a moment." in response.text
    assert element(response.text, "email").attributes["value"] == EMAIL
    for secret in (EMAIL, PASSWORD):
        assert secret not in caplog.text


async def test_nothing_secret_is_logged_on_the_way_in_and_out(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="applywell"):
        await submit(app, "/signup")
        await submit(app, "/login", password="not the password")
        response = await submit(app)

    token = response.cookies["applywell_session"]
    for secret in (EMAIL, PASSWORD, "not the password", token):
        assert secret not in caplog.text


async def test_the_session_cookie_is_protected(app: RunningApp) -> None:
    response = await submit(app, "/signup")

    cookies = response.headers["set-cookie"]
    assert response.status_code == 303
    assert "HttpOnly" in cookies
    assert "SameSite=strict" in cookies
    assert "Secure" not in cookies


async def test_production_marks_every_cookie_it_sets_or_clears_secure(
    production_settings: Settings, database: Database
) -> None:
    async with running_app(production_settings) as app, app.client() as client:
        https = app.url.replace("http:", "https:")
        await app.create_account()
        page = await client.get("/login")
        login_cookie = f"applywell_login={page.cookies['applywell_login']}"
        signed_in = await client.post(
            "/login",
            data={"email": EMAIL, "password": PASSWORD, "csrf_token": csrf_token(page.text)},
            headers={"Cookie": login_cookie, "Origin": https},
        )
        session_cookie = f"applywell_session={signed_in.cookies['applywell_session']}"
        overview = await client.get("/", headers={"Cookie": session_cookie})
        signed_out = await client.post(
            "/logout",
            data={"csrf_token": csrf_token(overview.text)},
            headers={"Cookie": session_cookie, "Origin": https},
        )
        stale = await client.get("/", headers={"Cookie": "applywell_session=stale"})

    cookies = [
        cookie
        for response in (page, signed_in, signed_out, stale)
        for cookie in response.headers.get_list("set-cookie")
    ]
    names = [cookie.split("=", 1)[0] for cookie in cookies]
    assert names == [
        "applywell_login",
        "applywell_session",
        "applywell_device",
        "applywell_login",
        "applywell_session",
        "applywell_session",
    ]
    assert all("; Secure" in cookie for cookie in cookies)


async def test_signing_out_ends_the_session_even_for_a_copied_cookie(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, token), app.client() as thief:
        thief.cookies.set("applywell_session", client.cookies["applywell_session"])
        response = await client.post("/logout", data={"csrf_token": token})
        after = await thief.get("/")

    assert response.headers["location"] == "/login"
    assert after.headers["location"] == "/login?expired=1"
    assert await count(database, AccountSessionRecord) == 1


async def test_a_session_outlives_a_restart(settings: Settings, database: Database) -> None:
    async with running_app(settings) as app:
        signed_in = await app.new_session()
    async with running_app(settings) as app, app.client() as client:
        client.cookies.set("applywell_session", signed_in.token.get_secret_value())
        response = await client.get("/")

    assert response.status_code == 200


async def test_an_oversized_form_is_refused(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.post("/login", data={"password": "x" * 100_000})

    assert response.status_code == 413


async def test_the_fields_are_marked_up_for_a_password_manager(app: RunningApp) -> None:
    async with app.client() as client:
        new = (await client.get("/signup")).text
        await app.create_account()
        returning = (await client.get("/login")).text

    email = {
        "class": "control__input",
        "id": "email",
        "name": "email",
        "type": "text",
        "inputmode": "email",
        "autocapitalize": "none",
        "spellcheck": "false",
        "autocomplete": "username",
        "required": "",
        "autofocus": "",
    }
    assert element(new, "email").attributes == email
    assert element(returning, "email").attributes == email
    assert element(new, "password").attributes["autocomplete"] == "new-password"
    assert element(new, "password").attributes["aria-describedby"] == "password-hint"
    assert element(returning, "password").attributes == {
        "class": "control__input",
        "id": "password",
        "name": "password",
        "type": "password",
        "autocapitalize": "none",
        "spellcheck": "false",
        "autocomplete": "current-password",
        "required": "",
    }
    for page in (new, returning):
        [reveal] = [item for item in elements(page) if "data-reveal" in item.attributes]
        assert (reveal.attributes["type"], reveal.attributes["aria-controls"]) == (
            "button",
            "password",
        )


async def assert_refused_with_a_fresh_form(
    client: httpx2.AsyncClient, path: str, refused: httpx2.Response
) -> None:
    assert (refused.status_code, refused.headers["location"]) == (303, f"{path}?retry=1")
    assert "applywell_session" not in client.cookies
    form = (await client.get(refused.headers["location"])).text
    assert "was too old to use" in form
    accepted = await submit_access_form(client, csrf_token(form), path)
    assert accepted.headers["location"] == "/setup"


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_a_form_left_open_until_its_cookie_is_gone_can_be_tried_again(
    app: RunningApp, path: str
) -> None:
    if path == "/login":
        await app.create_account()
    async with app.client() as client:
        token = csrf_token((await client.get(path)).text)
        client.cookies.clear()

        refused = await submit_access_form(client, token, path)

        await assert_refused_with_a_fresh_form(client, path, refused)


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_a_token_that_does_not_match_is_refused_with_a_fresh_form(
    app: RunningApp, path: str
) -> None:
    if path == "/login":
        await app.create_account()
    async with app.client() as client, app.client() as other:
        foreign_token = csrf_token((await other.get(path)).text)
        await client.get(path)

        refused = await submit_access_form(client, foreign_token, path)

        await assert_refused_with_a_fresh_form(client, path, refused)


async def test_a_second_sign_in_tab_ends_on_the_dashboard(app: RunningApp) -> None:
    await app.create_account()
    async with app.client() as client:
        token = await form_token(client)
        await submit_access_form(client, token)

        second = await submit_access_form(client, token)
        landed = await client.get(second.headers["location"])

    assert (landed.status_code, landed.headers["location"]) == (303, "/")


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_without_the_login_cookie_no_token_is_ever_accepted(
    app: RunningApp, database: Database, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(app.context.csrf, "matches", lambda *_: True)
    async with app.client() as client:
        refused = await submit_access_form(client, "anything", path)

    assert refused.headers["location"] == f"{path}?retry=1"
    assert "applywell_session" not in refused.headers.get("set-cookie", "")
    assert await count(database, AccountRecord) == 0


@pytest.mark.parametrize("path", ["/login", "/signup"])
async def test_someone_signed_in_is_sent_past_the_way_in(app: RunningApp, path: str) -> None:
    async with app.signed_in_client() as (client, _):
        response = await client.get(path)

    assert (response.status_code, response.headers["location"]) == (303, "/")


async def test_a_session_lasts_as_long_as_the_setting_says(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    lifetime = AccountSessionRecord.expires_at - AccountSessionRecord.created_at
    async with (
        running_app(app_settings(session_lifetime_seconds=3600)) as app,
        app.signed_in_client(),
        database.unit_of_work() as session,
    ):
        lifetimes = set(await session.scalars(select(lifetime)))

    assert lifetimes == {timedelta(hours=1)}


async def test_an_expired_session_is_explained_and_removed(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, _):
        await expire_sessions(database)

        stream = await client.get("/events", headers={"Accept": "text/event-stream"})
        assert stream.status_code == 401
        assert "set-cookie" not in stream.headers
        page = await client.get("/")
        assert page.headers["location"] == "/login?expired=1"
        assert "applywell_session" not in client.cookies
        explained = await client.get(page.headers["location"])

    assert "Your session ended. Sign in again." in explained.text
