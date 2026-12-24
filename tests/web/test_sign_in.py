import asyncio
from collections.abc import Callable

import httpx2
import pytest

from applywell.config import Settings
from applywell.db.connection import Database
from tests.web.conftest import RunningApp, csrf_token, running_app
from tests.web.markup import element


async def submit(app: RunningApp, password: str) -> tuple[int, str, str | None]:
    async with app.client() as client:
        token = csrf_token((await client.get("/login")).text)
        response = await client.post("/login", data={"password": password, "csrf_token": token})
    return response.status_code, response.text, response.headers.get("set-cookie")


async def test_the_session_cookie_is_protected(app: RunningApp) -> None:
    status, _, cookies = await submit(app, app.settings.app_password.get_secret_value())

    assert status == 303
    assert cookies
    assert "HttpOnly" in cookies
    assert "SameSite=strict" in cookies
    assert "Secure" not in cookies


async def test_production_marks_every_cookie_it_sets_or_clears_secure(
    production_settings: Settings, database: Database
) -> None:
    async with running_app(production_settings) as app, app.client() as client:
        https = app.url.replace("http:", "https:")
        page = await client.get("/login")
        login_cookie = f"applywell_login={page.cookies['applywell_login']}"
        signed_in = await client.post(
            "/login",
            data={
                "password": app.settings.app_password.get_secret_value(),
                "csrf_token": csrf_token(page.text),
            },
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
        "applywell_login",
        "applywell_session",
        "applywell_session",
    ]
    assert all("; Secure" in cookie for cookie in cookies)


async def test_wrong_and_empty_passwords_are_explained(app: RunningApp) -> None:
    wrong_status, wrong_page, _ = await submit(app, "not-the-password")
    empty_status, empty_page, _ = await submit(app, "")

    assert (wrong_status, empty_status) == (422, 422)
    assert "That password is not right" in wrong_page
    assert "not-the-password" not in wrong_page
    assert "Enter your password" in empty_page


async def test_repeated_attempts_are_rate_limited(app: RunningApp) -> None:
    for _ in range(app.settings.login_max_attempts):
        await submit(app, "not-the-password")

    status, page, _ = await submit(app, app.settings.app_password.get_secret_value())

    assert status == 429
    assert "Too many attempts. Try again in 5 minutes." in page


async def test_signing_out_ends_the_session_even_for_a_copied_cookie(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token), app.client() as thief:
        thief.cookies.set("applywell_session", client.cookies["applywell_session"])
        response = await client.post("/logout", data={"csrf_token": token})
        after = await thief.get("/")

    assert response.headers["location"] == "/login"
    assert after.status_code == 303


async def test_an_oversized_form_is_refused(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.post("/login", data={"password": "x" * 100_000})

    assert response.status_code == 413


FIELD = {
    "class": "field__input",
    "id": "password",
    "name": "password",
    "type": "password",
    "autocomplete": "current-password",
    "required": None,
    "autofocus": None,
}


async def test_the_password_field_is_marked_up_correctly(app: RunningApp) -> None:
    async with app.client() as client:
        first = (await client.get("/login")).text
    _, wrong, _ = await submit(app, "not-the-password")

    assert element(first, "password").attributes == FIELD | {"aria-describedby": "password-hint"}
    assert element(first, "password-hint").tag == "p"
    assert element(wrong, "password").attributes == FIELD | {
        "aria-invalid": "true",
        "aria-describedby": "password-error",
    }
    assert element(wrong, "password-error").tag == "p"


async def submit_form(client: httpx2.AsyncClient, app: RunningApp, token: str) -> httpx2.Response:
    password = app.settings.app_password.get_secret_value()
    return await client.post("/login", data={"password": password, "csrf_token": token})


async def assert_refused_with_a_fresh_form(
    client: httpx2.AsyncClient, app: RunningApp, refused: httpx2.Response
) -> None:
    assert (refused.status_code, refused.headers["location"]) == (303, "/login?retry=1")
    assert "applywell_session" not in client.cookies
    form = (await client.get(refused.headers["location"])).text
    assert "That sign-in page was too old to use" in form
    accepted = await submit_form(client, app, csrf_token(form))
    assert accepted.headers["location"] == "/"


async def test_a_form_left_open_until_its_cookie_is_gone_can_be_tried_again(
    app: RunningApp,
) -> None:
    async with app.client() as client:
        token = csrf_token((await client.get("/login")).text)
        client.cookies.clear()

        refused = await submit_form(client, app, token)

        await assert_refused_with_a_fresh_form(client, app, refused)


async def test_a_token_that_does_not_match_is_refused_with_a_fresh_form(app: RunningApp) -> None:
    async with app.client() as client, app.client() as other:
        foreign_token = csrf_token((await other.get("/login")).text)
        await client.get("/login")

        refused = await submit_form(client, app, foreign_token)

        await assert_refused_with_a_fresh_form(client, app, refused)


async def test_a_second_sign_in_tab_ends_on_the_dashboard(app: RunningApp) -> None:
    async with app.client() as client:
        token = csrf_token((await client.get("/login")).text)
        await submit_form(client, app, token)

        second = await submit_form(client, app, token)
        landed = await client.get(second.headers["location"])

    assert (landed.status_code, landed.headers["location"]) == (303, "/")


async def test_without_the_login_cookie_no_token_is_ever_accepted(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app.context.signer, "csrf_matches", lambda *_: True)
    async with app.client() as client:
        refused = await submit_form(client, app, "anything")

    assert refused.headers["location"] == "/login?retry=1"
    assert "applywell_session" not in refused.headers.get("set-cookie", "")


async def test_signing_in_clears_the_count_of_attempts(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(login_max_attempts=2)) as app:
        password = app.settings.app_password.get_secret_value()
        statuses = [
            (await submit(app, attempt))[0]
            for attempt in ("not-the-password", password, "not-the-password", password)
        ]

    assert statuses == [422, 303, 422, 303]


async def test_someone_signed_in_is_sent_past_the_sign_in_page(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        response = await client.get("/login")

    assert (response.status_code, response.headers["location"]) == (303, "/")


async def test_an_expired_session_is_explained_and_removed(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with (
        running_app(app_settings(session_lifetime_seconds=1)) as app,
        app.client() as client,
    ):
        token = csrf_token((await client.get("/login")).text)
        await submit_form(client, app, token)
        await asyncio.sleep(2.1)

        stream = await client.get("/events", headers={"Accept": "text/event-stream"})
        assert stream.status_code == 401
        assert "set-cookie" not in stream.headers
        page = await client.get("/")
        assert page.headers["location"] == "/login?expired=1"
        assert "applywell_session" not in client.cookies
        explained = await client.get(page.headers["location"])

    assert "Your session ended. Sign in again." in explained.text
