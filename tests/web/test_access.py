from collections.abc import Callable

import pytest

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.web.middleware.headers import CONTENT_SECURITY_POLICY
from applywell.web.routes import overview
from tests.web.conftest import RunningApp, csrf_token, running_app

PROTECTED = ["/", "/agent/status", "/nowhere", "/logout"]


@pytest.mark.parametrize("path", PROTECTED)
async def test_pages_need_a_session(app: RunningApp, path: str) -> None:
    async with app.client() as client:
        response = await client.get(path)

    assert response.status_code == 303
    assert response.headers["location"] == "/login"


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
    assert 'applywell_session=""' in response.headers["set-cookie"]


async def test_a_stale_session_is_explained(app: RunningApp) -> None:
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
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        response = await client.post(
            "/agent/pause",
            data={"csrf_token": token},
            headers={"Origin": app.url.replace("http:", "https:")},
        )

    assert response.status_code == 403


async def test_behind_https_only_an_https_origin_is_accepted(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with (
        running_app(app_settings(session_cookie_secure=True)) as app,
        app.client() as client,
    ):
        page = await client.get("/login")
        cookie = f"applywell_login={page.cookies['applywell_login']}"
        form = {
            "password": app.settings.app_password.get_secret_value(),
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
    async def fail(_: object) -> None:
        raise RuntimeError("internal-detail-that-must-not-leak")

    monkeypatch.setattr(overview, "get_agent_state", fail)
    async with app.client() as client:
        client.cookies.set("applywell_session", app.context.signer.issue()[0])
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
