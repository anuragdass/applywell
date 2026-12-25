import asyncio
from collections.abc import Callable

from pydantic import BaseModel

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.events import send_heartbeat
from applywell.schemas.agent import WorkerStatus
from tests.conftest import eventually
from tests.web.conftest import RunningApp, running_app
from tests.web.markup import element, elements
from tests.web.test_live_updates import terminate_listener

HTMX = {"HX-Request": "true"}


class HtmxConfig(BaseModel):
    timeout: int


async def beat(app: RunningApp, database: Database) -> None:
    async with database.unit_of_work() as session:
        await send_heartbeat(session)

    async def online() -> bool:
        return app.context.presence.status is WorkerStatus.ONLINE

    await eventually(online)


async def test_first_run_shows_an_honest_empty_state(app: RunningApp, database: Database) -> None:
    async with app.signed_in_client() as (client, _):
        starting = (await client.get("/")).text
        await beat(app, database)
        running = (await client.get("/")).text

    assert "Checking" in starting
    assert "Running" in running
    assert "Nothing has been applied for yet" in running
    assert 'aria-current="page"' in running


async def test_pause_and_resume_work_with_and_without_htmx(
    app: RunningApp, database: Database
) -> None:
    await beat(app, database)
    async with app.signed_in_client() as (client, token):
        form = {"csrf_token": token}
        paused = await client.post("/agent/pause", data=form, headers=HTMX)
        repeated = await client.post("/agent/pause", data=form, headers=HTMX)
        plain = await client.post("/agent/resume", data=form)
        page = (await client.get("/")).text

    assert "Paused" in paused.text
    assert "/agent/resume" in paused.text
    assert "<html" not in paused.text
    assert repeated.status_code == 200
    assert (plain.status_code, plain.headers["location"]) == (303, "/")
    assert "Running" in page


async def test_a_silent_worker_is_reported_as_not_responding(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    settings = app_settings(heartbeat_timeout_seconds=0.3)
    async with running_app(settings) as app:

        async def offline() -> bool:
            return app.context.presence.status is WorkerStatus.OFFLINE

        await eventually(offline)
        async with app.signed_in_client() as (client, _):
            assert "Not responding" in (await client.get("/")).text


async def test_not_responding_gives_the_command_and_no_button(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(heartbeat_timeout_seconds=0.3)) as app:

        async def offline() -> bool:
            return app.context.presence.status is WorkerStatus.OFFLINE

        await eventually(offline)
        async with app.signed_in_client() as (client, _):
            page = (await client.get("/")).text

    assert "Applications are on hold" in page
    assert "docker compose restart redis worker beat" in page
    [copy] = [item for item in elements(page) if "data-copy" in item.attributes]
    assert copy.attributes["data-copy"] == "docker compose restart redis worker beat"
    assert "agent-toggle" not in page


async def test_a_reconnected_listener_checks_again_before_judging_the_worker(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    async with running_app(app_settings(heartbeat_timeout_seconds=2)) as app:

        async def offline() -> bool:
            return app.context.presence.status is WorkerStatus.OFFLINE

        async def disconnected() -> bool:
            return not app.context.listener.connected.is_set()

        async def reconnected() -> bool:
            return app.context.listener.connected.is_set()

        await eventually(offline)
        await terminate_listener(database)
        await eventually(disconnected)
        assert app.context.presence.status is WorkerStatus.STARTING
        await eventually(reconnected)
        assert app.context.presence.status is WorkerStatus.STARTING
        await eventually(offline)


async def test_an_old_notice_is_cleared_by_the_next_successful_action(
    app: RunningApp, database: Database
) -> None:
    async with app.signed_in_client() as (client, token):
        fragment = (
            await client.post("/agent/pause", data={"csrf_token": token}, headers=HTMX)
        ).text

    assert element(fragment, "notices").attributes == {
        "id": "notices",
        "hx-swap-oob": "innerHTML",
    }
    assert fragment.rstrip().endswith('<div id="notices" hx-swap-oob="innerHTML"></div>')


async def test_health_reports_readiness(app: RunningApp) -> None:
    async with app.client() as client:
        response = await client.get("/healthz")

    assert (response.status_code, response.json()) == (200, {"status": "ok"})


async def test_an_unreachable_database_gives_a_friendly_503(
    app_settings: Callable[..., Settings],
) -> None:
    settings = app_settings(postgres_port=1, heartbeat_timeout_seconds=0.3)
    async with running_app(settings, wait_for_listener=False) as app, app.client() as client:
        health = await client.get("/healthz")
        client.cookies.set("applywell_session", "a-token-nobody-can-check")
        page = await client.get("/")
        fragment = await client.get("/agent/status", headers=HTMX)
        await asyncio.sleep(0.6)
        assert app.context.presence.status is WorkerStatus.STARTING

    assert health.status_code == page.status_code == fragment.status_code == 503
    assert "Temporarily unavailable" in page.text
    assert fragment.headers["HX-Retarget"] == "#agent-status"
    assert "updates by itself when the database is back" in fragment.text
    assert not [
        item for item in elements(fragment.text) if "notice" in str(item.attributes.get("class"))
    ]
    [retry] = [item for item in elements(fragment.text) if "hx-get" in item.attributes]
    assert (retry.tag, retry.attributes["hx-get"]) == ("form", "/agent/status")
    assert "hx-trigger" not in retry.attributes
    assert "Try again" in fragment.text
    for text in (page.text, fragment.text):
        assert "Traceback" not in text
        assert "psycopg" not in text
        assert settings.postgres_password.get_secret_value() not in text


async def test_the_browser_waits_longer_than_the_server_may_take(
    app_settings: Callable[..., Settings], database: Database
) -> None:
    settings = app_settings(
        db_pool_timeout_seconds=7, db_connect_timeout_seconds=3, db_statement_timeout_seconds=40
    )
    async with running_app(settings) as app, app.signed_in_client() as (client, _):
        page = elements((await client.get("/")).text)

    [config] = [item for item in page if item.attributes.get("name") == "htmx-config"]
    assert HtmxConfig.model_validate_json(config.attributes["content"] or "").timeout == 55_000
