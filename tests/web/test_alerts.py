import logging
from collections.abc import AsyncGenerator
from datetime import timedelta

import httpx2
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, func, select, update

from applywell.config import Settings
from applywell.db import push_subscriptions
from applywell.db.connection import Database
from applywell.db.models import PushKeyRecord, PushSubscriptionRecord
from applywell.schemas.push import new_vapid_private_key
from applywell.web.cookies import ALERTS_COOKIE
from tests.conftest import eventually, expire_sessions
from tests.push_service import Browser, PushService, signed_claims
from tests.web.conftest import (
    EMAIL,
    RunningApp,
    csrf_token,
    running_app,
    submit_access_form,
)

OTHER_EMAIL = "other@example.com"


@pytest.fixture
def service(app: RunningApp, monkeypatch: pytest.MonkeyPatch) -> PushService:
    return fake_service(app, monkeypatch)


def fake_service(app: RunningApp, monkeypatch: pytest.MonkeyPatch) -> PushService:
    service = PushService()
    monkeypatch.setattr(app.context.alerts, "_transport", service)
    return service


@pytest.fixture
async def signed_in(app: RunningApp) -> AsyncGenerator[tuple[httpx2.AsyncClient, str]]:
    async with app.signed_in_client() as signed:
        yield signed


async def server_key(app: RunningApp) -> str:
    async def made() -> bool:
        return await app.context.alerts.keys() is not None

    await eventually(made)
    keys = await app.context.alerts.keys()
    assert keys
    return keys.server_key


async def age_subscriptions(database: Database, seconds: int = 60) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(PushSubscriptionRecord).values(
                created_at=func.now() - timedelta(seconds=seconds)
            )
        )


def with_new_keys(app: RunningApp, monkeypatch: pytest.MonkeyPatch) -> None:
    changed = app.settings.model_copy(
        update={
            "vapid_private_key": SecretStr(new_vapid_private_key()),
            "vapid_contact_email": "owner@example.com",
        }
    )
    monkeypatch.setattr(app.context.alerts, "_settings", changed)


async def turn_on(
    app: RunningApp, client: httpx2.AsyncClient, token: str, browser: Browser, **changes: str
) -> httpx2.Response:
    fields = browser.subscription.model_dump()
    fields |= {"server_key": await server_key(app), "csrf_token": token} | changes
    if ALERTS_COOKIE not in client.cookies:
        await client.get("/settings/alerts")
    return await client.post("/settings/alerts", data=fields)


async def press(client: httpx2.AsyncClient, token: str, action: str) -> httpx2.Response:
    return await client.post(f"/settings/alerts/{action}", data={"csrf_token": token})


async def endpoints(database: Database) -> list[str]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(PushSubscriptionRecord.endpoint)))


async def test_a_person_turns_alerts_on_tests_them_and_turns_them_off(
    app: RunningApp,
    service: PushService,
    signed_in: tuple[httpx2.AsyncClient, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    client, token = signed_in
    browser = Browser()

    turned_on = await turn_on(app, client, token, browser)

    assert (turned_on.status_code, turned_on.headers["location"]) == (303, "/settings/alerts")
    cookie = turned_on.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    page = await client.get("/settings/alerts")
    assert "data-alerts-kept" in page.text
    assert 'id="alerts-renewal"' in page.text
    for secret in browser.subscription.model_dump().values():
        assert secret not in page.text

    sent = await press(client, token, "test")

    assert sent.headers["location"] == "/settings/alerts?done=sent"
    assert browser.read(service.received[0]).path == "/settings/alerts"
    assert "Test alert sent" in (await client.get("/settings/alerts?done=sent")).text

    off = await press(client, token, "off")

    assert off.headers["location"] == "/settings/alerts?done=off"
    assert await endpoints(app.context.database) == []
    assert ALERTS_COOKIE in client.cookies
    assert "secret-capability" not in caplog.text


@pytest.mark.parametrize(
    "address",
    ["https://127.0.0.1/secret-inside", "https://xn--a.notify.windows.com/secret-inside"],
)
async def test_an_unknown_push_service_is_refused(
    app: RunningApp,
    signed_in: tuple[httpx2.AsyncClient, str],
    caplog: pytest.LogCaptureFixture,
    address: str,
) -> None:
    client, token = signed_in

    response = await turn_on(app, client, token, Browser(), endpoint=address)

    assert response.status_code == 422
    assert "secret-inside" not in caplog.text
    assert "does not know" in response.text
    assert "secret-inside" not in response.text
    assert await endpoints(app.context.database) == []


async def test_a_page_made_with_other_keys_is_asked_to_turn_on_again(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in

    response = await turn_on(app, client, token, Browser(), server_key="an-older-key")

    assert "Turn alerts on again" in response.text
    assert await endpoints(app.context.database) == []


async def test_viewing_the_page_changes_nothing_when_the_keys_have(
    app: RunningApp,
    service: PushService,
    signed_in: tuple[httpx2.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    with_new_keys(app, monkeypatch)

    page = await client.get("/settings/alerts")

    assert page.status_code == 200
    assert "has changed. Turn alerts on again" in page.text
    assert "data-alerts-kept" not in page.text
    assert len(await endpoints(app.context.database)) == 1

    response = await press(client, token, "test")

    assert response.status_code == 409
    assert "has changed. Turn alerts on again" in response.text
    assert await endpoints(app.context.database) == []
    assert service.received == []


@pytest.mark.parametrize(("age", "outcome"), [(11, (409, 0)), (5, (503, 1))])
async def test_a_subscription_that_is_gone_is_removed_unless_it_was_just_made(
    app: RunningApp,
    service: PushService,
    signed_in: tuple[httpx2.AsyncClient, str],
    age: int,
    outcome: tuple[int, int],
) -> None:
    status, left = outcome
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    await age_subscriptions(app.context.database, age)
    service.status = 410

    response = await press(client, token, "test")

    assert response.status_code == status
    assert ("Turn them on again" if status == 409 else "Try again in a moment") in response.text
    assert len(await endpoints(app.context.database)) == left


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ((429, {"Retry-After": "120"}), (503, "Try again in 2 minutes.")),
        ((429, {"Retry-After": "86400"}), (503, "Try again in 24 hours.")),
        ((500, {}), (503, "Try again in a moment.")),
        ((403, {}), (502, "refused it")),
    ],
)
async def test_a_test_alert_that_is_not_taken_says_what_to_do(
    app: RunningApp,
    service: PushService,
    signed_in: tuple[httpx2.AsyncClient, str],
    answer: tuple[int, dict[str, str]],
    shown: tuple[int, str],
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    service.status, service.headers = answer

    response = await press(client, token, "test")

    assert response.status_code == shown[0]
    assert shown[1] in response.text
    assert response.headers.get("retry-after") == answer[1].get("Retry-After")
    assert len(await endpoints(app.context.database)) == 1


async def test_test_alerts_are_limited(
    app: RunningApp, service: PushService, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    for _ in range(app.settings.push_test_max_attempts):
        await press(client, token, "test")

    response = await press(client, token, "test")

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert len(service.received) == app.settings.push_test_max_attempts


async def test_a_browser_without_alerts_gets_no_test(
    app: RunningApp, service: PushService, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in

    response = await press(client, token, "test")

    assert response.status_code == 409
    assert service.received == []


@pytest.mark.parametrize("path", ["", "/renew", "/test", "/off"])
async def test_a_change_needs_the_forms_token(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str], path: str
) -> None:
    client, _ = signed_in

    response = await client.post(f"/settings/alerts{path}", data={"csrf_token": "wrong"})

    assert response.status_code == 403


async def test_signing_out_ends_the_browsers_alerts(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())

    response = await client.post("/logout", data={"csrf_token": token})

    assert response.headers["location"] == "/login"
    assert await endpoints(app.context.database) == []


async def test_signing_out_after_the_session_ran_out_ends_them_too(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    await expire_sessions(app.context.database)

    response = await client.post("/logout", data={"csrf_token": token})

    assert response.headers["location"] == "/login?expired=1"
    assert await endpoints(app.context.database) == []


async def test_a_session_that_runs_out_keeps_the_alerts(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    await expire_sessions(app.context.database)

    await client.get("/settings/alerts")

    assert len(await endpoints(app.context.database)) == 1


@pytest.mark.parametrize(("email", "left"), [(OTHER_EMAIL, 0), (EMAIL, 1)])
async def test_only_another_account_signing_in_ends_the_alerts(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str], email: str, left: int
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    await app.create_account(email)
    await expire_sessions(app.context.database)

    page = await client.get("/login")
    response = await submit_access_form(client, csrf_token(page.text), email=email)

    assert response.status_code == 303
    assert len(await endpoints(app.context.database)) == left


async def test_an_account_cannot_reach_anothers_subscription(
    app: RunningApp, service: PushService, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    turned_on = await turn_on(app, client, token, Browser())
    stolen = turned_on.cookies[ALERTS_COOKIE]

    async with app.signed_in_client(OTHER_EMAIL) as (other, other_token):
        other.cookies.set(ALERTS_COOKIE, stolen)
        response = await press(other, other_token, "test")

    assert response.status_code == 409
    assert service.received == []


async def renew(
    app: RunningApp, client: httpx2.AsyncClient, token: str, browser: Browser, **changes: str
) -> httpx2.Response:
    fields = browser.subscription.model_dump()
    fields |= {"server_key": await server_key(app), "csrf_token": token} | changes
    return await client.post("/settings/alerts/renew", data=fields)


async def test_a_renewal_follows_the_browser_and_never_turns_alerts_on(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    renewed = Browser(endpoint="https://fcm.googleapis.com/fcm/send/the-new-one")
    await client.get("/settings/alerts")

    assert (await renew(app, client, token, renewed)).status_code == 204
    assert await endpoints(app.context.database) == []

    await turn_on(app, client, token, Browser())
    await renew(app, client, token, renewed, server_key="another-key")
    assert await endpoints(app.context.database) == [Browser().endpoint]

    response = await renew(app, client, token, renewed)

    assert await endpoints(app.context.database) == [renewed.endpoint]
    assert "Max-Age=34560000" in response.headers["set-cookie"]


async def test_alerts_turned_on_with_an_unread_answer_still_end_at_sign_out(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    await client.get("/settings/alerts")
    before = dict(client.cookies)
    await turn_on(app, client, token, Browser())
    assert len(await endpoints(app.context.database)) == 1
    client.cookies.clear()
    client.cookies.update(before)

    await client.post("/logout", data={"csrf_token": token})

    assert await endpoints(app.context.database) == []


async def test_keys_that_are_missing_for_a_while_do_not_part_a_browser_from_its_alerts(
    app: RunningApp,
    signed_in: tuple[httpx2.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, token = signed_in
    await turn_on(app, client, token, Browser())
    assert len(await endpoints(app.context.database)) == 1
    with monkeypatch.context() as without_keys:
        unkeyed = app.settings.model_copy(update={"debug": False})
        without_keys.setattr(app.context.alerts, "_settings", unkeyed)
        assert "Alerts are not ready yet" in (await client.get("/settings/alerts")).text

    await client.post("/logout", data={"csrf_token": token})

    assert await endpoints(app.context.database) == []


async def test_a_browser_that_was_not_named_turns_nothing_on(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    fields = Browser().subscription.model_dump()
    fields |= {"server_key": await server_key(app), "csrf_token": token}

    response = await client.post("/settings/alerts", data=fields)

    assert response.status_code == 409
    assert "Alerts were not turned on" in response.text
    assert await endpoints(app.context.database) == []


async def test_turning_on_as_the_session_ends_leads_to_signing_in(
    app: RunningApp,
    signed_in: tuple[httpx2.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def ended(*_: object) -> bool:
        return False

    client, token = signed_in
    monkeypatch.setattr(push_subscriptions, "hold_live_session", ended)

    response = await turn_on(app, client, token, Browser())

    assert response.headers["location"].startswith("/login")
    assert await endpoints(app.context.database) == []


async def test_an_account_keeps_its_ten_newest_browsers(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, token = signed_in
    addresses = [f"https://fcm.googleapis.com/fcm/send/{number}" for number in range(11)]
    for address in addresses:
        client.cookies.delete(ALERTS_COOKIE)
        await turn_on(app, client, token, Browser(endpoint=address))

    assert sorted(await endpoints(app.context.database)) == sorted(addresses[1:])


@pytest.mark.parametrize("configured", [None, "owner@example.com"])
async def test_a_test_alert_is_short_lived_and_names_a_contact(
    app: RunningApp,
    service: PushService,
    signed_in: tuple[httpx2.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
    configured: str | None,
) -> None:
    client, token = signed_in
    if configured:
        with_new_keys(app, monkeypatch)
    await turn_on(app, client, token, Browser())

    await press(client, token, "test")

    sent = service.received[0]
    assert sent.headers["ttl"] == "60"
    claims = signed_claims(sent, await server_key(app))
    assert claims["sub"] == f"mailto:{configured or 'applywell@example.com'}"


@pytest.mark.parametrize("path", ["/test", "/off"])
async def test_an_address_left_in_the_bar_leads_back_to_the_settings(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str], path: str
) -> None:
    client, _ = signed_in

    response = await client.get(f"/settings/alerts{path}")

    assert (response.status_code, response.headers["location"]) == (303, "/settings/alerts")


async def kept_keys(database: Database) -> list[str]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(PushKeyRecord.private_key)))


async def forget_keys(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(delete(PushKeyRecord))


async def test_local_mode_makes_its_key_pair_at_startup_and_only_once(
    settings: Settings, database: Database
) -> None:
    await forget_keys(database)
    async with running_app(settings) as first, running_app(settings) as second:
        assert await server_key(first) == await server_key(second)

    made = await kept_keys(database)
    async with running_app(settings) as restarted:
        await server_key(restarted)

    assert len(made) == 1
    assert await kept_keys(database) == made


async def test_viewing_the_page_makes_no_key(
    app: RunningApp, signed_in: tuple[httpx2.AsyncClient, str]
) -> None:
    client, _ = signed_in
    await server_key(app)
    await forget_keys(app.context.database)

    page = await client.get("/settings/alerts")

    assert page.status_code == 200
    assert await kept_keys(app.context.database) == []


async def test_shutting_down_closes_the_connections_to_the_push_services(
    settings: Settings, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running_app(settings) as app:
        service = fake_service(app, monkeypatch)

    assert service.closed


async def test_the_service_worker_is_served_to_anybody_and_is_never_stale(
    app: RunningApp,
) -> None:
    async with app.client() as client:
        response = await client.get("/service-worker.js")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert '"fetch"' not in response.text


async def test_production_without_keys_offers_no_alerts(
    production_settings: Settings, database: Database
) -> None:
    await forget_keys(database)
    async with running_app(production_settings) as app:
        await app.create_account()
        async with app.client() as client:
            client.headers["Origin"] = app.url.replace("http:", "https:")
            session = await app.new_session()
            client.cookies.set("applywell_session", session.token.get_secret_value())
            page = await client.get("/settings/alerts")
            token = app.context.csrf.token(str(session.session.id))
            refused = await press(client, token, "test")

    assert "Browser alerts are not available" in page.text
    assert 'id="alerts-on"' not in page.text
    assert refused.status_code == 404
    assert await kept_keys(database) == []
