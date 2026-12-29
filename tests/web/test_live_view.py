import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx2
import pytest

from applywell.clients.live_channel import LiveChannel
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.submissions import stop_submission
from applywell.schemas.applications import WantedJob
from applywell.schemas.live_view import (
    HandMoves,
    KeyPress,
    NothingNew,
    PageFrame,
    Typing,
)
from applywell.schemas.profile import FullName
from applywell.schemas.submission_states import Stop
from applywell.services.profile import save_user_fact
from tests.conftest import eventually
from tests.db.test_submissions import approve_as_shown, claim, end, only
from tests.graphs.test_application import ai
from tests.web.conftest import RunningApp
from tests.web.markup import element
from tests.web.test_applications import OTHER_PERSON, job, path, save
from tests.web.test_sending import act, begin, offered, ready_job

__all__ = ["ai", "job", "ready_job"]

FRAME = PageFrame(width=390, height=600, picture="/9j/")
MOVES = HandMoves(moves=(Typing(text="secret-91c4"), KeyPress(key="Tab")))


@pytest.fixture
async def attended(database: Database, ready_job: WantedJob) -> WantedJob:
    assert await approve_as_shown(database, ready_job, attended=True)
    return ready_job


def live(wanted: WantedJob) -> str:
    return f"{path(wanted)}/live"


async def channel_of(app: RunningApp, database: Database) -> LiveChannel:
    return LiveChannel(app.server.context.redis, (await only(database)).id)


async def hand(
    client: httpx2.AsyncClient, token: str, wanted: WantedJob, moves: str
) -> httpx2.Response:
    return await save(client, token, f"{live(wanted)}/hand", moves=moves)


@asynccontextmanager
async def pictures(
    client: httpx2.AsyncClient, wanted: WantedJob
) -> AsyncGenerator[AsyncGenerator[PageFrame]]:
    async with client.stream("GET", f"{live(wanted)}/view") as response:
        assert response.headers["content-type"].startswith("text/event-stream")

        async def frames() -> AsyncGenerator[PageFrame]:
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    yield PageFrame.model_validate_json(line.removeprefix("data: "))

        yield frames()


async def test_a_stopped_application_is_finished_by_the_person(
    app: RunningApp, database: Database, ready_job: WantedJob
) -> None:
    assert await approve_as_shown(database, ready_job)
    async with database.unit_of_work() as session:
        await stop_submission(session, await claim(database, ready_job), Stop(reason="captcha"))
    async with app.signed_in_client() as (client, token):
        stopped = (await client.get(path(ready_job))).text
        screen = await act(client, token, ready_job, "finish")
        beside = (await client.get(path(ready_job))).text
        withdrawn = await act(client, token, ready_job, "withdraw")

    assert "You can finish it here" in stopped
    assert offered(stopped)[0] == "finish"
    assert "Finish your application" in screen
    assert "page is being opened and filled in" in screen
    assert "This usually takes about a minute" in screen
    assert "up to 8 minutes" in screen
    assert "You are finishing this application yourself" in beside
    assert f'href="{live(ready_job)}"' in beside
    assert "not sent until you approve it again" in withdrawn


async def test_an_application_that_changed_is_shown_again_before_its_page_opens(
    app: RunningApp, ready_job: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        page = await act(client, token, ready_job, "finish", seen="another")

    assert "Nothing was done, because this application has changed." in page


async def test_the_pictures_reach_the_person_and_their_hand_the_page(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    channel = await channel_of(app, database)
    async with (
        app.signed_in_client() as (client, token),
        channel.hands() as hands,
        pictures(client, attended) as frames,
        asyncio.timeout(10),
    ):
        assert await channel.show(NothingNew()) == 1
        await channel.show(FRAME)
        assert await anext(frames) == FRAME
        answer = await hand(client, token, attended, MOVES.model_dump_json())
        assert answer.status_code == 204
        assert await anext(hands) == MOVES


async def test_a_person_who_leaves_no_longer_counts(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    channel = await channel_of(app, database)
    async with app.signed_in_client() as (client, _):
        async with pictures(client, attended):
            assert await channel.show(FRAME) == 1

        async def nobody() -> bool:
            return await channel.show(FRAME) == 0

        await eventually(nobody, 5)


async def test_a_sign_out_ends_the_pictures(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    channel = await channel_of(app, database)
    async with (
        app.signed_in_client() as (client, token),
        pictures(client, attended) as frames,
        asyncio.timeout(10),
    ):
        await channel.show(FRAME)
        await anext(frames)
        await save(client, token, "/logout")

        with pytest.raises(StopAsyncIteration):
            await anext(frames)


async def test_a_slow_viewer_gets_the_newest_picture(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    channel = await channel_of(app, database)
    async with (
        app.signed_in_client() as (client, _),
        pictures(client, attended) as frames,
        asyncio.timeout(20),
    ):
        for number in range(1, 200):
            await channel.show(FRAME.model_copy(update={"width": number, "picture": "A" * 400_000}))
        received = 0
        async for frame in frames:
            received += 1
            if frame.width == 199:
                break

    assert received < 199


@pytest.mark.parametrize("place", ["", "/state", "/view"])
async def test_nobody_sees_the_page_of_another_person(
    app: RunningApp, database: Database, attended: WantedJob, place: str
) -> None:
    await app.create_account(OTHER_PERSON)
    async with app.signed_in_client(OTHER_PERSON) as (client, token):
        seen = await client.get(f"{live(attended)}{place}")
        async with (await channel_of(app, database)).hands():
            acted = await hand(client, token, attended, MOVES.model_dump_json())

    assert "Gardener" not in seen.text
    assert seen.status_code != 200
    assert acted.status_code == 404


async def test_nothing_is_shown_without_an_open_page(app: RunningApp, ready_job: WantedJob) -> None:
    async with app.signed_in_client() as (client, token):
        screen = await client.get(live(ready_job))
        state = await state_of(client, ready_job)
        view = await client.get(f"{live(ready_job)}/view")
        acted = await hand(client, token, ready_job, MOVES.model_dump_json())

    assert (screen.status_code, screen.headers["location"]) == (303, path(ready_job))
    assert (state.status_code, state.headers["HX-Redirect"]) == (204, path(ready_job))
    assert (view.status_code, acted.status_code) == (404, 404)


async def test_a_hand_without_a_page_to_act_on_is_told_so(
    app: RunningApp, attended: WantedJob
) -> None:
    async with app.signed_in_client() as (client, token):
        acted = await hand(client, token, attended, MOVES.model_dump_json())

    assert acted.status_code == 409


@pytest.mark.parametrize(
    "moves",
    [
        "",
        "secret-91c4",
        '{"moves": []}',
        '{"moves": [{"kind": "typing", "text": "secret-91c4\\n"}]}',
        '{"moves": [{"kind": "key", "key": "secret-91c4"}]}',
        json.dumps({"moves": [{"kind": "key", "key": "Tab"}] * 51}),
    ],
)
async def test_what_is_no_hand_is_refused_and_not_repeated(
    app: RunningApp,
    database: Database,
    attended: WantedJob,
    caplog: pytest.LogCaptureFixture,
    moves: str,
) -> None:
    async with (
        app.signed_in_client() as (client, token),
        (await channel_of(app, database)).hands(),
    ):
        refused = await hand(client, token, attended, moves)

    assert 400 <= refused.status_code < 500
    assert "secret-91c4" not in refused.text + caplog.text


async def test_a_hand_needs_the_token_of_the_session(app: RunningApp, attended: WantedJob) -> None:
    async with app.signed_in_client() as (client, _):
        refused = await hand(client, "forged", attended, MOVES.model_dump_json())

    assert refused.status_code == 403


async def state_of(client: httpx2.AsyncClient, wanted: WantedJob) -> httpx2.Response:
    return await client.get(f"{live(wanted)}/state", headers={"HX-Request": "true"})


async def test_the_state_follows_the_application_to_its_end(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        opening = (await state_of(client, attended)).text
        async with database.unit_of_work() as session:
            await set_paused(session, attended.account_id, paused=True)
        paused = (await state_of(client, attended)).text
        async with database.unit_of_work() as session:
            await set_paused(session, attended.account_id, paused=False)
        claimed = await claim(database, attended)
        await begin(database, claimed)
        sending = (await state_of(client, attended)).text
        await end(database, claimed, "sent")
        ended = await state_of(client, attended)

    assert "is being opened" in opening
    assert "is paused" in paused
    assert "on its way" in sending
    assert ended.headers["HX-Redirect"] == path(attended)


async def test_the_state_says_that_the_answers_are_looked_at_again_first(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    async with app.signed_in_client() as (client, _):
        page = (await client.get(live(attended))).text
        await save_user_fact(attended.account_id, FullName(name="Robin Reed"), database=database)
        waiting = (await state_of(client, attended)).text
        async with database.unit_of_work() as session:
            await set_paused(session, attended.account_id, paused=True)
        while_paused = (await state_of(client, attended)).text

    heard = element(page, "live-state").attributes["hx-trigger"] or ""
    assert {"sse:profile", "sse:session-expired", "htmx:sseError from:body"} <= set(
        heard.split(", ")
    )
    assert "cannot be sent as it was filled in" in waiting
    assert "Your answers are looked at again first" in while_paused
    assert "is paused" in while_paused
    assert "Your answers are looked at again first" in waiting
    assert "is being opened" not in waiting


async def test_what_the_person_finished_is_not_called_what_was_sent(
    app: RunningApp, database: Database, attended: WantedJob
) -> None:
    claimed = await claim(database, attended)
    await begin(database, claimed)
    await end(database, claimed, "sent")
    async with app.signed_in_client() as (client, _):
        page = (await client.get(path(attended))).text

    assert "You finished this application on the employer&#39;s page" in page
    assert "What was filled in for you" in page
    assert "what the employer received" not in page
