import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

import pytest
from sqlalchemy import func, select

from applywell.clients.job_feed import BoardUnavailableError
from applywell.clients.live_channel import LiveChannel
from applywell.db.agent_state import set_paused
from applywell.db.connection import Database
from applywell.db.models import WaitingAlertRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.live_view import (
    HandMove,
    HandMoves,
    KeyPress,
    Look,
    PageFrame,
    Typing,
)
from applywell.schemas.submission_states import Stop
from applywell.schemas.submissions import SentAnswers, SubmissionClaim
from applywell.services.application_sending import (
    SendingTools,
    put_back,
    record_failed_attempt,
)
from applywell.services.applications import withdraw_approval
from applywell.services.attended_sending import attend_application
from tests.conftest import eventually
from tests.db.test_submissions import approve_as_shown, claim, only, shown
from tests.practice_form import Answer
from tests.services.test_application_sending import (
    EXTRA,
    SHOWN,
    Employer,
    approved,
    employer,
    opened,
    tools,
)

__all__ = ["approved", "employer", "tools"]

pytestmark = pytest.mark.timeout(60)

NOT_FINISHED = Stop(reason="not_finished")
# From the field that was filled in last, Tab goes to the button and Enter presses it.
SEND = (KeyPress(key="Tab"), KeyPress(key="Enter"))


@pytest.fixture
def patient(tools: SendingTools) -> SendingTools:
    quick = tools.settings.model_copy(
        update={
            "live_view_arrival_seconds": 1.0,
            "live_view_absence_seconds": 2.0,
            "live_view_quiet_seconds": 0.2,
            "live_view_frames_per_second": 20.0,
        }
    )
    return replace(tools, settings=quick)


@pytest.fixture
async def attended(database: Database, approved: WantedJob) -> WantedJob:
    assert await withdraw_approval(approved, database=database)
    assert await approve_as_shown(database, approved, attended=True)
    return approved


@dataclass
class Viewer:
    channel: LiveChannel
    frames: list[PageFrame]

    async def sees_the_page(self, times: int = 1) -> None:
        wanted = len(self.frames) + times

        async def seen() -> bool:
            return len(self.frames) >= wanted

        await eventually(seen, 20)

    async def does(self, *moves: HandMove) -> None:
        assert await self.channel.act(HandMoves(moves=moves))


@asynccontextmanager
async def looking(tools: SendingTools, claimed: SubmissionClaim) -> AsyncGenerator[Viewer]:
    viewer = Viewer(LiveChannel(tools.redis, claimed.submission_id), [])

    async def look() -> None:
        async with viewer.channel.view() as view:
            async for message in view:
                if isinstance(message, PageFrame):
                    viewer.frames.append(message)

    looks = asyncio.create_task(look())
    try:
        yield viewer
    finally:
        looks.cancel()
        await asyncio.wait([looks])


async def finish(
    tools: SendingTools, wanted: WantedJob, act: Callable[[Viewer], Awaitable[None]]
) -> None:
    claimed = await claim(tools.database, wanted)
    async with asyncio.TaskGroup() as group:
        group.create_task(attend_application(claimed, tools))
        async with looking(tools, claimed) as viewer:
            await viewer.sees_the_page()
            await act(viewer)


async def test_the_person_finishes_what_was_filled_in_and_sends_it(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    employer.practice.parts = [SHOWN, EXTRA]
    states: list[str] = []

    async def note() -> None:
        states.append((await only(database)).state)

    employer.practice.before_answering = note

    async def act(viewer: Viewer) -> None:
        await viewer.does(Look(width=400, height=500))
        await viewer.does(KeyPress(key="Tab"), Typing(text="Alder"), *SEND)
        await ends(database, attended, "sent")

    await finish(patient, attended, act)

    [arrived] = employer.practice.applications
    assert json.loads(arrived)["job_application"] == {
        "first_name": "Asha",
        "question_7": "Alder",
    }
    assert states == ["sending"]
    assert SentAnswers.model_validate((await only(database)).sent).finished_by_hand
    # Lightpanda, which these settings name, could not have shown it.
    assert opened(patient) == ["chromium"]


async def ends(database: Database, wanted: WantedJob, state: str) -> None:
    async def reached() -> bool:
        return (await shown(database, wanted)).submission == state

    await eventually(reached, 20)


async def test_a_refusal_leaves_the_page_open_for_another_try(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    employer.practice.answer = Answer(
        422, {"code": "captcha-failed", "security_code_recipient": "asha@example.org"}
    )

    async def refused_and_open_again() -> bool:
        record = await only(database)
        return record.begun_at is not None and record.state == "approved"

    async def act(viewer: Viewer) -> None:
        await viewer.does(*SEND)
        await eventually(refused_and_open_again, 20)
        employer.practice.answer = Answer()
        await viewer.does(Typing(text="AB12CD34"), *SEND)
        await ends(database, attended, "sent")

    await finish(patient, attended, act)

    assert len(employer.practice.applications) == 2
    assert b'"security-input-7":"4"' in employer.practice.applications[1]


async def test_no_page_is_opened_when_nobody_waits_for_it(
    database: Database, patient: SendingTools, attended: WantedJob
) -> None:
    await attend_application(await claim(database, attended), patient)

    assert opened(patient) == []
    assert (await shown(database, attended)).stop == NOT_FINISHED


async def test_the_page_is_closed_when_the_person_has_left(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    async def act(_: Viewer) -> None:
        pass

    await finish(patient, attended, act)

    assert (await shown(database, attended)).stop == NOT_FINISHED
    assert employer.practice.applications == []


async def test_looking_away_for_a_moment_closes_nothing(
    database: Database, patient: SendingTools, attended: WantedJob
) -> None:
    claimed = await claim(database, attended)
    async with asyncio.TaskGroup() as group:
        group.create_task(attend_application(claimed, patient))
        async with looking(patient, claimed) as viewer:
            await viewer.sees_the_page()
        await asyncio.sleep(1)
        async with looking(patient, claimed) as viewer:
            await viewer.does(Look(width=400, height=500))
            await viewer.sees_the_page()
            await asyncio.sleep(1.5)
            await viewer.does(*SEND)
            await ends(database, attended, "sent")


async def test_the_page_is_closed_while_there_is_still_time_for_an_answer(
    database: Database, patient: SendingTools, attended: WantedJob
) -> None:
    load_seconds = patient.settings.application_page_load_seconds
    short = patient.settings.model_copy(update={"browser_session_seconds": 2 * load_seconds + 3})

    async def act(_: Viewer) -> None:
        await ends(database, attended, "stopped")

    await finish(replace(patient, settings=short), attended, act)

    assert (await shown(database, attended)).stop == NOT_FINISHED


async def test_nothing_leaves_once_the_agent_is_paused(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    async def act(viewer: Viewer) -> None:
        async with database.unit_of_work() as session:
            await set_paused(session, attended.account_id, paused=True)
        await viewer.does(*SEND)
        await ends(database, attended, "stopped")

    await finish(patient, attended, act)

    assert employer.practice.applications == []


async def test_an_approval_that_was_withdrawn_sends_nothing(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    async def act(viewer: Viewer) -> None:
        assert await withdraw_approval(attended, database=database)
        await viewer.does(*SEND)

    await finish(patient, attended, act)

    assert employer.practice.applications == []
    assert (await shown(database, attended)).submission is None


async def test_what_was_on_its_way_when_the_view_broke_is_recorded(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    async def break_view() -> None:
        own = await patient.redis.client_getname()
        for connection in await patient.redis.client_list(_type="pubsub"):
            if connection["name"] == own:
                await patient.redis.client_kill_filter(_id=connection["id"])
        await asyncio.sleep(0.5)

    employer.practice.before_answering = break_view
    claimed = await claim(database, attended)
    sending = asyncio.create_task(attend_application(claimed, patient))
    async with looking(patient, claimed) as viewer:
        await viewer.sees_the_page()
        await viewer.does(*SEND)
        await sending

    assert (await shown(database, attended)).submission == "sent"


async def test_an_attended_application_is_tried_once_and_not_put_off(
    database: Database, patient: SendingTools, attended: WantedJob, employer: Employer
) -> None:
    claimed = await claim(database, attended)
    employer.status = 503
    async with looking(patient, claimed):
        with pytest.raises(BoardUnavailableError):
            await attend_application(claimed, patient)
    await record_failed_attempt(claimed, database=database, settings=patient.settings)
    assert (await shown(database, attended)).stop == Stop(reason="page_failed")

    assert await approve_as_shown(database, attended, attended=True)
    again = await claim(database, attended)
    await put_back(again, database=database, settings=patient.settings)
    assert (await shown(database, attended)).stop == NOT_FINISHED


async def test_who_attends_needs_no_alert(
    database: Database, patient: SendingTools, attended: WantedJob
) -> None:
    await attend_application(await claim(database, attended), patient)

    async with database.unit_of_work() as session:
        planned = await session.scalar(select(func.count()).select_from(WaitingAlertRecord))
    assert planned == 0


async def test_nothing_listens_any_more_once_it_is_over(
    database: Database, patient: SendingTools, attended: WantedJob
) -> None:
    viewers: list[Viewer] = []

    async def act(viewer: Viewer) -> None:
        viewers.append(viewer)
        await viewer.does(*SEND)
        await ends(database, attended, "sent")

    await finish(patient, attended, act)

    async def silent() -> bool:
        return not await viewers[0].channel.act(HandMoves(moves=SEND))

    await eventually(silent, 5)
