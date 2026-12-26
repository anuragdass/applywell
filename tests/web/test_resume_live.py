from uuid import UUID

import httpx2
import pytest

from applywell.db import resumes
from applywell.db.connection import Database
from applywell.schemas.stored_resumes import ReadingFailure, ResumeClaim
from tests.web.conftest import RunningApp
from tests.web.resume_uploads import HTMX, PATH, account_of, remove_shown, send_file, stored
from tests.web.sse import Received
from tests.web.test_account_isolation import OTHER_EMAIL
from tests.web.test_live_updates import change, event_stream, next_event

STORED = f"{PATH}/stored"


async def claim(app: RunningApp) -> ResumeClaim:
    kept = await stored(app)
    assert kept is not None
    async with app.context.database.unit_of_work() as session:
        claimed = await resumes.claim_resume_reading(session, kept.id, 60)
    assert claimed is not None
    return claimed


async def fail(app: RunningApp, held: ResumeClaim) -> None:
    async with app.context.database.unit_of_work() as session:
        await resumes.fail_resume_reading(session, held, ReadingFailure.NO_FACTS_FOUND)


async def fetch(client: httpx2.AsyncClient, shown: bool) -> httpx2.Response:
    return await client.get(STORED, params={"shown": shown}, headers=HTMX)


async def test_every_tab_of_the_account_hears_of_its_resume_and_no_one_else(
    app: RunningApp, database: Database
) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, _),
        event_stream(client) as first,
        event_stream(client) as second,
        event_stream(other) as others,
    ):
        for events in (first, second, others):
            await next_event(events)

        await send_file(client, token)
        await fail(app, await claim(app))
        await remove_shown(client, token)
        await change(database, await account_of(app, OTHER_EMAIL), True)

        for events in (first, second):
            for event_id in ("1", "2", "3", "4"):
                assert await next_event(events) == Received("resume", event_id)
        assert await next_event(others) == Received("state", "5")


async def test_a_stream_that_resumes_is_sent_each_kind_it_missed(
    app: RunningApp, database: Database
) -> None:
    account_id: UUID = await app.create_account()
    await change(database, account_id, True)
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        await claim(app)
        await change(database, account_id, False)
        async with event_stream(client, "1") as events:
            assert await next_event(events) == Received("resume", "2")
            assert await next_event(events) == Received("resume", "3")
            assert await next_event(events) == Received("state", "4")


async def test_an_update_replaces_only_what_it_says_of_a_resume_already_shown(
    app: RunningApp,
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token, file_name="mine.pdf")
        await fail(app, await claim(app))
        update = await fetch(client, shown=True)

    assert (update.headers["HX-Retarget"], update.headers["HX-Reswap"]) == (
        "#stored-resume-details",
        "innerHTML",
    )
    assert "mine.pdf" in update.text
    assert "could not read it" in update.text
    assert update.text.count("<form") == 1
    assert 'id="resume-read-again-form"' in update.text
    for untouched in ("<section", "<details", "resume-shown", "Reload this page"):
        assert untouched not in update.text


async def test_an_update_puts_the_panel_in_when_a_resume_first_appears(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        update = await fetch(client, shown=False)

    assert (update.headers["HX-Retarget"], update.headers["HX-Reswap"]) == (
        "#stored-resume",
        "outerHTML",
    )
    assert "Remove this resume" in update.text
    assert 'id="resume-skip" hidden hx-swap-oob="true"' in update.text
    assert "Skip for now" not in update.text
    assert "resume-form" not in update.text
    assert 'type="file"' not in update.text


async def test_an_update_takes_the_panel_out_and_offers_the_skip_again(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        update = await fetch(client, shown=True)

    assert update.headers["HX-Retarget"] == "#stored-resume"
    assert 'id="resume-skip" hx-swap-oob="true"' in update.text
    assert "Skip for now" in update.text
    assert "Remove this resume" not in update.text
    assert 'type="file"' not in update.text


async def test_an_update_with_nothing_to_show_swaps_nothing(app: RunningApp) -> None:
    async with app.signed_in_client() as (client, _):
        update = await fetch(client, shown=False)

    assert update.headers["HX-Reswap"] == "none"
    assert "Skip for now" not in update.text


async def test_an_update_tells_an_account_only_of_its_own_resume(app: RunningApp) -> None:
    async with (
        app.signed_in_client() as (client, token),
        app.signed_in_client(OTHER_EMAIL) as (other, _),
    ):
        await send_file(client, token, file_name="mine.pdf")
        update = await fetch(other, shown=True)

    assert "mine.pdf" not in update.text


@pytest.mark.parametrize("finished", [False, True])
async def test_only_an_unfinished_reading_tells_a_person_without_scripts_to_reload(
    app: RunningApp, finished: bool
) -> None:
    async with app.signed_in_client() as (client, token):
        await send_file(client, token)
        if finished:
            await fail(app, await claim(app))
        page = (await client.get(PATH)).text

    reload = '<noscript><p class="muted">Reload this page later'
    assert (reload in page) is not finished
    assert ('<p class="muted live-only" data-done>' in page) is finished
