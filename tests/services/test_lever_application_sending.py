"""An application to a Lever job, from the wish to apply to what became of it."""

from collections.abc import AsyncGenerator
from dataclasses import replace
from uuid import UUID

import httpx2
import pytest
from playwright.async_api import Browser
from sqlalchemy import update

from applywell.db.application_forms import claim_form_reading
from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Job as PastJob
from applywell.schemas.profile import FullName, Residence
from applywell.schemas.submission_states import Stop
from applywell.services.application_sending import SendingTools
from applywell.services.form_reading import read_claimed_form
from tests.db.test_submissions import approve_as_shown, shown
from tests.graphs.test_application import outcomes, prepare, state
from tests.practice_lever import JOB_ID, PracticeLever, application_page
from tests.services.reading_samples import upload
from tests.services.test_application_sending import (
    PracticeBrowser,
    attempt,
    employer,
    opened,
    tools,
)
from tests.services.test_open_jobs import Job, add_board, add_job, decide

__all__ = ["employer", "tools"]

pytestmark = pytest.mark.timeout(60)


@pytest.fixture
def practice() -> PracticeLever:
    return PracticeLever()


@pytest.fixture
async def lever(
    tools: SendingTools, offline_browser: Browser, practice: PracticeLever
) -> AsyncGenerator[SendingTools]:
    def answer(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text=application_page(*practice.sections))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as http:
        browsers = PracticeBrowser(tools.settings, offline_browser, practice)
        yield replace(tools, http=http, browsers=browsers)


@pytest.fixture
async def approved(database: Database, lever: SendingTools, account_id: UUID) -> WantedJob:
    board_id = await add_board(database, "acme", "Acme")
    async with database.unit_of_work() as session:
        await session.execute(update(JobBoardRecord).values(platform="lever", region="global"))
    posting_id = await add_job(database, board_id, "Gardener", Job(external_id=JOB_ID))
    wanted = WantedJob(account_id=account_id, posting_id=posting_id)
    await upload(database, account_id)
    for fact in (
        FullName(name="Asha Testwell"),
        Residence(city="Kolkata", region="West Bengal", country="IN"),
        PastJob(employer="Example Mill", title="Miller", current=True),
    ):
        await state(fact, database, wanted)
    await decide(database, account_id, posting_id, "apply")
    async with database.unit_of_work() as session:
        claim = await claim_form_reading(session, posting_id, 60)
    assert claim is not None
    await read_claimed_form(claim, database=database, http=lever.http, settings=lever.settings)
    await prepare(database, lever.settings, wanted, with_model=False)
    assert await approve_as_shown(database, wanted)
    return wanted


async def test_a_job_on_lever_is_applied_to_from_the_profile_alone(
    database: Database, lever: SendingTools, approved: WantedJob, practice: PracticeLever
) -> None:
    assert await outcomes(database) == {
        "resume": "answered",
        "name": "answered",
        "email": "answered",
        "phone": "left_empty",
        "location": "answered",
        "org": "left_empty",
    }

    await attempt(lever, approved)

    assert opened(lever) == ["lightpanda"]
    assert (len(practice.uploads), len(practice.applications)) == (1, 1)
    assert (await shown(database, approved)).submission == "sent"


async def test_a_captcha_on_lever_waits_for_the_person(
    database: Database, lever: SendingTools, approved: WantedJob, practice: PracticeLever
) -> None:
    practice.sends["captcha"] = "challenges"

    await attempt(lever, approved)

    assert practice.applications == []
    wanted = await shown(database, approved)
    assert (wanted.submission, wanted.stop) == ("stopped", Stop(reason="captcha"))
