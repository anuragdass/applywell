import asyncio
from collections.abc import Callable

import pytest
from pydantic import SecretStr
from sqlalchemy import exc

from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.schemas.accounts import LiveSession
from applywell.web.live.outage import DATABASE_BACK
from applywell.web.middleware.headers import CONTENT_SECURITY_POLICY
from applywell.web.routes import overview
from tests.conftest import add_account, eventually
from tests.tcp_link import TcpLink
from tests.web.conftest import EMAIL, PASSWORD, RunningApp, csrf_token, running_app

PROTECTED = ["/", "/agent/status", "/nowhere", "/logout"]


@pytest.mark.parametrize("path", PROTECTED)
async def test_pages_need_a_session(app: RunningApp, path: str) -> None:
    async with app.client() as client:
        response = await client.get(path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


async def test_every_part_of_an_open_page_hears_that_the_session_ended(app: RunningApp) -> None:
    await app.create_account()
    async with app.client() as client:
        client.cookies.set("applywell_session", "ended", domain="127.0.0.1")
        parts = [
            await client.get(path, headers={"HX-Request": "true"})
            for path in ("/agent/status", "/overview/next?seen=x&thing=x")
        ]
        login = await client.get(parts[-1].headers["HX-Redirect"])
        left = client.cookies.get("applywell_session")
        later = await client.get("/")

    assert [one.headers["HX-Redirect"] for one in parts] == ["/login?expired=1"] * 2
    assert "Your session ended. Sign in again." in login.text
    assert left is None
    assert later.headers["location"] == "/login"


@pytest.mark.parametrize("path", ["/agent/pause", "/agent/resume", "/logout"])
async def test_changes_need_a_session(app: RunningApp, path: str) -> None:
    async with app.client() as client:
        response = await client.post(path)

    assert response.headers["location"] == "/login"


async def test_the_event_stream_needs_a_session(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.get("/events", headers={"Accept": "text/event-stream"})

    assert response.status_code == 401


async def test_an_htmx_request_without_a_valid_session_leaves_the_page(app: RunningApp) -> None:
    async with app.client() as client:
        client.cookies.set("applywell_session", "tampered")
        response = await client.get("/agent/status", headers={"HX-Request": "true"})

    assert response.status_code == 401
    assert response.headers["HX-Redirect"] == "/login?expired=1"
    assert response.text == ""
    assert "set-cookie" not in response.headers


async def test_what_a_script_asks_for_leaves_the_end_of_the_session_to_be_told(
    app: RunningApp,
) -> None:
    async with app.client() as client:
        client.cookies.set("applywell_session", "ended")
        by_script = await client.post(
            "/agent/pause", headers={"Origin": app.url, "Sec-Fetch-Mode": "cors"}
        )
        by_person = await client.get("/", headers={"Sec-Fetch-Mode": "navigate"})

    assert by_script.status_code == 401
    assert "set-cookie" not in by_script.headers
    assert by_person.headers["location"] == "/login?expired=1"


async def test_a_stale_session_is_explained(app: RunningApp) -> None:
    await app.create_account()
    async with app.client() as client:
        response = await client.get("/login?expired=1")

    assert "Your session ended" in response.text


async def test_a_forged_host_is_refused(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.get("/login", headers={"Host": "evil.example"})

    assert response.status_code == 400
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:1"},
        {"Origin": "http://["},
    ],
)
async def test_a_cross_origin_change_is_refused(app: RunningApp, headers: dict[str, str]) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post("/agent/pause", data={"csrf_token": token}, headers=headers)

    assert response.status_code == 403


async def test_a_change_without_an_origin_needs_fetch_metadata(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        del client.headers["Origin"]
        refused = await client.post("/agent/pause", data={"csrf_token": token})
        allowed = await client.post(
            "/agent/pause", data={"csrf_token": token}, headers={"Sec-Fetch-Site": "same-origin"}
        )

    assert (refused.status_code, allowed.status_code) == (403, 303)


@pytest.mark.parametrize("token", [None, "wrong"])
async def test_a_change_needs_the_csrf_token(app: RunningApp, token: str | None) -> None:
    async with app.signed_in_client() as (client, _):
        response = await client.post(
            "/agent/pause", data={} if token is None else {"csrf_token": token}
        )

    assert response.status_code == 403


async def test_security_headers_are_sent(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        page = await client.get("/")
        asset = await client.get("/static/css/app.css")

    assert page.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["referrer-policy"] == "same-origin"
    assert page.headers["cache-control"] == "no-store"
    assert asset.headers["cache-control"] == "no-cache"
    assert "server" not in page.headers
    assert " style=" not in page.text
    assert "<script>" not in page.text


async def test_unknown_addresses_show_the_not_found_page(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        response = await client.get("/nowhere")
        docs = await client.get("/docs")

    assert response.status_code == docs.status_code == 404
    assert "Page not found" in response.text


async def test_the_origin_must_use_the_scheme_the_dashboard_is_served_on(
    app: RunningApp, caplog: pytest.LogCaptureFixture
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post(
            "/agent/pause",
            data={"csrf_token": token},
            headers={"Origin": app.url.replace("http:", "https:")},
        )

    assert response.status_code == 403
    assert "set SESSION_COOKIE_SECURE=true" in caplog.text


async def test_in_production_only_an_https_origin_is_accepted(
    production_settings: Settings, database: Database
) -> None:
    async with running_app(production_settings) as app, app.client() as client:
        await app.create_account()
        page = await client.get("/login")
        cookie = f"applywell_login={page.cookies['applywell_login']}"
        form = {
            "email": EMAIL,
            "password": PASSWORD,
            "csrf_token": csrf_token(page.text),
        }
        secure = app.url.replace("http:", "https:")
        plain = await client.post("/login", data=form, headers={"Cookie": cookie})
        proxied = await client.post(
            "/login", data=form, headers={"Cookie": cookie, "Origin": secure}
        )

    assert (plain.status_code, proxied.status_code) == (403, 303)


@pytest.mark.parametrize("htmx", [False, True])
async def test_an_unexpected_error_shows_a_safe_page(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, htmx: bool
) -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError("internal-detail-that-must-not-leak")

    monkeypatch.setattr(overview, "get_agent_state", fail)
    signed_in = await app.new_session()
    async with app.client() as client:
        client.cookies.set("applywell_session", signed_in.token.get_secret_value())
        response = await client.get(
            "/agent/status" if htmx else "/", headers={"HX-Request": "true"} if htmx else {}
        )

    assert response.status_code == 500
    assert "Something went wrong" in response.text
    assert "internal-detail" not in response.text
    assert "Traceback" not in response.text
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers.get("HX-Retarget") == ("#notices" if htmx else None)


def database_away() -> exc.OperationalError:
    return exc.OperationalError("SELECT", None, Exception("server closed the connection"))


@pytest.mark.parametrize(
    ("path", "headers"),
    [
        ("/", {}),
        ("/login", {}),
        ("/signup", {}),
        ("/agent/status", {"HX-Request": "true"}),
        ("/events", {"Accept": "text/event-stream"}),
    ],
)
async def test_a_session_that_cannot_be_looked_up_is_unavailable_and_kept(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, path: str, headers: dict[str, str]
) -> None:
    async def fail(_: SecretStr) -> None:
        raise database_away()

    signed_in = await app.new_session()
    monkeypatch.setattr(app.context.accounts, "find_session", fail)
    async with app.client() as client:
        client.cookies.set("applywell_session", signed_in.token.get_secret_value())
        response = await client.get(path, headers=headers)

    assert response.status_code == 503
    assert "set-cookie" not in response.headers
    assert "location" not in response.headers
    assert "hx-redirect" not in response.headers
    assert signed_in.token.get_secret_value() not in response.text


@pytest.mark.parametrize("path", ["/static/css/app.css", "/healthz"])
async def test_no_session_is_looked_up_for_assets_and_health(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    looked_up: list[SecretStr] = []

    async def record(token: SecretStr) -> None:
        looked_up.append(token)

    monkeypatch.setattr(app.context.accounts, "find_session", record)
    async with app.client() as client:
        client.cookies.set("applywell_session", "anything")
        response = await client.get(path)

    assert response.status_code == 200
    assert looked_up == []


async def test_a_stream_asked_for_during_an_outage_says_nothing_and_ends_when_it_is_over(
    app_settings: Callable[..., Settings], settings: Settings, database: Database
) -> None:
    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        proxied = app_settings(
            postgres_host="127.0.0.1", postgres_port=link.port, listener_backoff_max_seconds=1
        )
        async with running_app(proxied) as app, app.client() as client:
            link.cut()

            async def disconnected() -> bool:
                return not app.context.listener.connected.is_set()

            await eventually(disconnected)
            client.cookies.set("applywell_session", "nobody-can-check-this")
            async with client.stream(
                "GET", "/events", headers={"Accept": "text/event-stream"}
            ) as response:
                assert response.status_code == 200
                await pause_new_account(database)
                await link.restore()
                async with asyncio.timeout(10):
                    body = "".join([chunk async for chunk in response.aiter_text()])
            refused = await client.get("/events", headers={"Accept": "text/event-stream"})

            assert app.context.broker.subscriber_count == 0

    assert body == DATABASE_BACK
    assert refused.status_code == 401


async def pause_new_account(database: Database) -> None:
    account_id = await add_account(database)
    async with database.unit_of_work() as session:
        await set_paused(session, account_id, True)


async def test_a_sign_out_while_a_stream_is_being_opened_still_closes_it(
    app: RunningApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed_in = await app.new_session()
    find_session = app.context.accounts.find_session
    signed_out: list[bool] = []

    async def find_then_sign_out(token: SecretStr) -> LiveSession | None:
        found = await find_session(token)
        if not signed_out:
            signed_out.append(True)
            await app.context.accounts.end_session(signed_in.session.id, None)
            app.context.broker.close_session(signed_in.session.id)
        return found

    monkeypatch.setattr(app.context.accounts, "find_session", find_then_sign_out)
    async with app.client() as client:
        client.cookies.set("applywell_session", signed_in.token.get_secret_value())
        response = await client.get("/events", headers={"Accept": "text/event-stream"})

    assert response.status_code == 401
    assert app.context.broker.subscriber_count == 0
