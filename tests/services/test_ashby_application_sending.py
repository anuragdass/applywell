"""An application to an Ashby job, from the wish to apply to what became of it."""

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
from applywell.schemas.profile import FullName, Residence
from applywell.schemas.submission_states import Stop
from applywell.services.application_sending import SendingTools
from applywell.services.form_reading import read_claimed_form
from tests.db.test_submissions import approve_as_shown, shown
from tests.graphs.test_application import outcomes, prepare, state
from tests.practice_ashby import (
    JOB_ID,
    PracticeAshby,
    answer,
    entry,
    failed,
    section,
)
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
def practice() -> PracticeAshby:
    return PracticeAshby(answer(section(entry("linkedin", "LinkedIn", "Url"))))


@pytest.fixture
async def ashby(
    tools: SendingTools, offline_browser: Browser, practice: PracticeAshby
) -> AsyncGenerator[SendingTools]:
    def respond(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=practice.form)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as http:
        browsers = PracticeBrowser(tools.settings, offline_browser, practice)
        yield replace(tools, http=http, browsers=browsers)


@pytest.fixture
async def approved(database: Database, ashby: SendingTools, account_id: UUID) -> WantedJob:
    board_id = await add_board(database, "acme", "Acme")
    async with database.unit_of_work() as session:
        await session.execute(update(JobBoardRecord).values(platform="ashby"))
    posting_id = await add_job(database, board_id, "Gardener", Job(external_id=JOB_ID))
    wanted = WantedJob(account_id=account_id, posting_id=posting_id)
    await upload(database, account_id)
    for fact in (
        FullName(name="Asha Testwell"),
        Residence(city="Kolkata", region="West Bengal", country="IN"),
    ):
        await state(fact, database, wanted)
    await decide(database, account_id, posting_id, "apply")
    async with database.unit_of_work() as session:
        claim = await claim_form_reading(session, posting_id, 60)
    assert claim is not None
    await read_claimed_form(claim, database=database, http=ashby.http, settings=ashby.settings)
    await prepare(database, ashby.settings, wanted, with_model=False)
    assert await approve_as_shown(database, wanted)
    return wanted


async def test_a_job_on_ashby_is_applied_to_from_the_profile_alone(
    database: Database, ashby: SendingTools, approved: WantedJob, practice: PracticeAshby
) -> None:
    assert await outcomes(database) == {
        "_systemfield_name": "answered",
        "_systemfield_email": "answered",
        "7a10": "left_empty",
        "_systemfield_location": "answered",
        "_systemfield_resume": "answered",
        "linkedin": "left_empty",
    }
    assert practice.saved == {}

    await attempt(ashby, approved)

    assert opened(ashby) == ["lightpanda"]
    assert practice.saved["_systemfield_name"] == "Asha Testwell"
    assert practice.saved["_systemfield_location"] == {"text": "Kolkata, West Bengal, India"}
    assert (len(practice.uploads), len(practice.applications)) == (1, 1)
    assert (await shown(database, approved)).submission == "sent"


async def test_an_answer_that_ashby_did_not_save_keeps_the_application_back(
    database: Database, ashby: SendingTools, approved: WantedJob, practice: PracticeAshby
) -> None:
    practice.cannot_save = {"_systemfield_location"}

    await attempt(ashby, approved)

    assert practice.applications == []
    wanted = await shown(database, approved)
    assert wanted.submission == "stopped"
    assert wanted.stop is not None
    assert wanted.stop.reason == "page_differs"
    assert [one.question_id for one in wanted.stop.problems] == ["_systemfield_location"]


async def test_an_application_that_seems_automated_waits_for_the_person(
    database: Database, ashby: SendingTools, approved: WantedJob, practice: PracticeAshby
) -> None:
    practice.says = failed("RECAPTCHA_SCORE_BELOW_THRESHOLD")

    await attempt(ashby, approved)

    wanted = await shown(database, approved)
    assert (wanted.submission, wanted.stop) == ("stopped", Stop(reason="captcha"))
