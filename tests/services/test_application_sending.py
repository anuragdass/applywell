from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID, uuid4

import httpx2
import pytest
from playwright.async_api import Browser, BrowserContext
from pydantic import JsonValue
from sqlalchemy import func, select, update

from applywell.clients.browser import BrowserSessions
from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import BoardUnavailableError
from applywell.clients.redis_client import create_redis
from applywell.config import BrowserKind, Settings
from applywell.db.agent_state import set_paused
from applywell.db.application_forms import find_form
from applywell.db.connection import Database
from applywell.db.models import ApplicationFormRecord, SubmissionRecord, WaitingAlertRecord
from applywell.schemas.application_answers import TextAnswer
from applywell.schemas.applications import WantedJob
from applywell.schemas.form_entries import EntryProblem
from applywell.schemas.profile import FullName
from applywell.schemas.submission_states import Stop
from applywell.schemas.submissions import SentAnswers, SubmissionClaim
from applywell.services.application_sending import (
    SendingTools,
    put_back,
    record_failed_attempt,
    send_application,
    stop_after_too_many_attempts,
)
from applywell.services.applications import AnswersGiven, answer_questions
from applywell.services.resume_text import read_resume
from tests.clients.test_greenhouse_form import application, question
from tests.clients.test_greenhouse_form import field as form_field
from tests.db.test_connection import checked_out
from tests.db.test_push_subscriptions import save
from tests.db.test_resumes import keep
from tests.db.test_submissions import (
    approve_as_shown,
    claim,
    end_lease_of_approved,
    only,
    records,
    shown,
    to_send,
)
from tests.graphs.test_application import TODAY, ai, due, outcomes, prepare, state
from tests.practice_form import ACME, Answer, PracticeForm
from tests.push_service import Browser as AlertedBrowser
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_open_jobs import Job, add_board, add_job, decide
from tests.services.test_resume_choice import (
    BETTER_LARGE,
    BETTER_SMALL,
    BOTH_TRUE,
    LARGE,
    REWORDED,
    WORK,
    Fitting,
)

__all__ = ["ai"]

pytestmark = pytest.mark.timeout(60)

FIRST_NAME = question("First name", form_field("first_name"), required=True)
SHOWN: dict[str, JsonValue] = {
    "kind": "textField",
    "id": "first_name",
    "label": "First name",
    "required": True,
}
EXTRA: dict[str, JsonValue] = {
    "kind": "textField",
    "id": "question_7",
    "label": "Favourite tree?",
    "required": True,
}

UPLOAD: dict[str, JsonValue] = {
    "kind": "upload",
    "id": "resume",
    "label": "CV",
    "required": True,
}
CV = question("CV", form_field("resume", "input_file"), required=True)

REFUSAL = Answer(422, {"code": "captcha-failed"})

type Told = Callable[[], Awaitable[bool]]


class Practice(Protocol):
    async def serve(self, context: BrowserContext) -> None: ...


class PracticeBrowser(BrowserSessions):
    def __init__(self, settings: Settings, browser: Browser, practice: Practice) -> None:
        super().__init__(settings)
        self.browser = browser
        self._practice = practice
        self.sessions: list[BrowserKind] = []

    @asynccontextmanager
    async def session(self, kind: BrowserKind | None = None) -> AsyncGenerator[BrowserContext]:
        self.sessions.append(kind or self._settings.browser_provider)
        context = await self.browser.new_context()
        await self._practice.serve(context)
        try:
            yield context
        finally:
            await context.close()


@dataclass
class Employer:
    """What the job's feed and its page say."""

    practice: PracticeForm = field(default_factory=lambda: PracticeForm([SHOWN]))
    asks: JsonValue = field(default_factory=lambda: application(FIRST_NAME, id=42))
    status: int = 200

    def answer(self, _: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(self.status, json=self.asks)


@pytest.fixture
def employer() -> Employer:
    return Employer()


@pytest.fixture
async def tools(
    database: Database, settings: Settings, offline_browser: Browser, employer: Employer
) -> AsyncGenerator[SendingTools]:
    quick = settings.model_copy(
        update={
            "application_page_step_seconds": 2,
            "application_page_load_seconds": 4,
            "browser_provider": "lightpanda",
        }
    )
    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(employer.answer)) as http,
        create_redis(quick, f"tests-{uuid4()}") as redis,
    ):
        yield SendingTools(
            database=database,
            browsers=PracticeBrowser(quick, offline_browser, employer.practice),
            http=http,
            redis=redis,
            settings=quick,
        )


@pytest.fixture
async def approved(database: Database, tools: SendingTools, account_id: UUID) -> WantedJob:
    wanted = await prepared(database, tools, account_id)
    assert await approve_as_shown(database, wanted)
    return wanted


async def prepared(database: Database, tools: SendingTools, account_id: UUID) -> WantedJob:
    board_id = await add_board(database, "acme", "Acme")
    posting_id = await add_job(database, board_id, "Gardener", Job(external_id="42"))
    form = await GreenhouseClient(tools.http, tools.settings).read_application_form(ACME, "42")
    async with database.unit_of_work() as session:
        session.add(
            ApplicationFormRecord(
                posting_id=posting_id, form=form.model_dump(mode="json"), read_at=func.now()
            )
        )
    wanted = WantedJob(account_id=account_id, posting_id=posting_id)
    await state(FullName(name="Asha Testwell"), database, wanted)
    await decide(database, account_id, posting_id, "apply")
    await prepare(database, tools.settings, wanted, with_model=False)
    return wanted


def opened(tools: SendingTools) -> list[BrowserKind]:
    assert isinstance(tools.browsers, PracticeBrowser)
    return tools.browsers.sessions


async def attempt(tools: SendingTools, approved: WantedJob) -> SubmissionClaim:
    claimed = await claim(tools.database, approved)
    await send_application(claimed, tools)
    return claimed


async def test_an_approved_application_is_filled_in_and_sent(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    await attempt(tools, approved)

    [arrived] = employer.practice.applications
    assert b'"first_name":"Asha"' in arrived
    assert (await shown(database, approved)).submission == "sent"
    kept = SentAnswers.model_validate((await only(database)).sent)
    assert [one.outcome.question_id for one in kept.settled] == ["first_name"]
    assert [fact.value for fact in kept.facts] == [FullName(name="Asha Testwell")]
    assert kept.resume_name is None
    assert opened(tools) == ["lightpanda"]


async def test_the_fitted_resume_that_the_person_chose_is_attached_and_recorded(
    ai: Settings, use_model: UseModel, tools: SendingTools, account_id: UUID, employer: Employer
) -> None:
    database = tools.database
    employer.practice.parts = [SHOWN, UPLOAD]
    employer.asks = application(FIRST_NAME, CV, id=42)
    await keep(database, account_id)
    wanted = await prepared(database, tools, account_id)
    await state(WORK, database, wanted)
    await was_read(database, wanted.posting_id, Asks("skill", ("Orchards",)))
    fitting = Fitting(database, ai, wanted, use_model)
    await fitting.make()
    assert await fitting.ask()
    await fitting.make(REWORDED, BOTH_TRUE)
    assert await fitting.use(1)
    assert await approve_as_shown(database, wanted)

    await attempt(tools, wanted)

    [uploaded] = employer.practice.uploads
    read = (await read_resume(uploaded)).text
    assert BETTER_SMALL in read
    assert LARGE in read
    assert BETTER_LARGE not in read
    sent = (await fitting.view()).written_resume
    assert sent is not None
    assert {BETTER_SMALL, LARGE} <= set(sent.texts())
    kept = SentAnswers.model_validate((await only(database)).sent)
    assert kept.resume_name == "Asha Testwell - Resume.pdf"


async def test_the_attempt_is_recorded_before_it_reaches_the_employer(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    states: list[str] = []

    async def note() -> None:
        states.append((await only(database)).state)

    employer.practice.before_answering = note

    await attempt(tools, approved)

    assert states == ["sending"]


async def test_no_connection_is_held_while_the_page_is_used(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    held: list[int] = []

    async def note() -> None:
        held.append(checked_out(database))

    employer.practice.before_answering = note

    await attempt(tools, approved)

    assert held == [0]


async def test_a_form_that_asks_something_else_now_is_prepared_anew_and_not_opened(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.asks = application(
        FIRST_NAME, question("Favourite tree?", form_field("question_7"), required=True), id=42
    )

    await attempt(tools, approved)

    assert opened(tools) == []
    assert await due(database) == [approved]
    async with database.unit_of_work() as session:
        form = await find_form(session, approved.posting_id)
    assert form is not None
    assert [one.id for one in form.questions] == ["first_name", "question_7"]
    await prepare(database, tools.settings, approved, with_model=False)
    assert await records(database) == []


async def test_an_answer_goes_with_its_question_when_the_form_changes(
    database: Database, tools: SendingTools, account_id: UUID, employer: Employer
) -> None:
    bird = question("Favourite bird?", form_field("question_8"), required=True)
    tree = question("Favourite tree?", form_field("question_7"), required=True)
    employer.asks = application(FIRST_NAME, tree, bird, id=42)
    wanted = await prepared(database, tools, account_id)
    await answer_questions(
        wanted,
        AnswersGiven(
            {"question_7": TextAnswer(text="Oak"), "question_8": TextAnswer(text="Owl")}, TODAY
        ),
        database=database,
        company_limit=tools.settings.company_limit,
    )
    assert await approve_as_shown(database, wanted)
    river = question("Favourite river?", form_field("question_7"), required=True)
    employer.asks = application(FIRST_NAME, river, bird, id=42)

    await attempt(tools, wanted)

    assert opened(tools) == []
    await prepare(database, tools.settings, wanted, with_model=False)
    assert await outcomes(database) == {
        "first_name": "answered",
        "question_7": "for_the_person",
        "question_8": "answered",
    }


async def test_what_the_page_asks_besides_stops_it_before_anything_is_sent(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.practice.parts = [SHOWN, EXTRA]

    await attempt(tools, approved)

    assert (await shown(database, approved)).stop == Stop(
        reason="page_differs",
        problems=(
            EntryProblem(question_id="question_7", obstacle="unanswered", asked="Favourite tree?"),
        ),
    )
    assert employer.practice.applications == []
    assert await to_send(database) == []


async def test_a_job_that_is_gone_stops_it(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.status = 404

    await attempt(tools, approved)

    assert (await shown(database, approved)).stop == Stop(reason="form_gone")
    assert opened(tools) == []


async def test_a_page_without_its_form_stops_it(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.practice.has_form = False

    await attempt(tools, approved)

    assert (await shown(database, approved)).stop == Stop(reason="form_gone")


async def test_a_refusal_by_the_employer_is_kept_and_can_be_tried_again(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.practice.answer = REFUSAL
    await attempt(tools, approved)
    assert (await shown(database, approved)).stop == Stop(reason="captcha")

    employer.practice.answer = Answer()
    assert await approve_as_shown(database, approved)
    await attempt(tools, approved)
    assert (await shown(database, approved)).submission == "sent"


async def test_without_an_answer_it_is_unconfirmed(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.practice.answer = None

    await attempt(tools, approved)

    assert (await shown(database, approved)).submission == "unconfirmed"
    assert await to_send(database) == []


async def test_a_pause_while_the_page_is_filled_in_keeps_it_from_leaving(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    claimed = await claim(database, approved)
    async with database.unit_of_work() as session:
        await set_paused(session, approved.account_id, paused=True)

    await send_application(claimed, tools)

    assert employer.practice.applications == []
    record = await only(database)
    assert (record.state, record.leased_until, record.unfinished_claims) == ("approved", None, 0)


async def test_answers_that_are_out_of_date_are_not_sent(
    database: Database, tools: SendingTools, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    await state(FullName(name="Someone Else"), database, approved)

    await send_application(claimed, tools)

    assert opened(tools) == []
    assert (await only(database)).unfinished_claims == 0


async def test_a_feed_that_fails_is_left_to_the_next_attempt(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    employer.status = 503
    claimed = await claim(database, approved)

    with pytest.raises(BoardUnavailableError):
        await send_application(claimed, tools)

    assert opened(tools) == []


async def test_attempts_are_counted_and_the_last_one_is_told(
    database: Database, tools: SendingTools, approved: WantedJob
) -> None:
    settings = tools.settings
    for _ in range(settings.submission_max_attempts):
        assert (await only(database)).state == "approved"
        await end_lease_of_approved(database)
        claimed = await claim(database, approved)
        assert not await stop_after_too_many_attempts(claimed, database=database, settings=settings)
        await record_failed_attempt(claimed, database=database, settings=settings)

    assert (await shown(database, approved)).stop == Stop(reason="page_failed")


async def test_attempts_that_end_with_their_process_are_given_up_too(
    database: Database, tools: SendingTools, approved: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(SubmissionRecord).values(
                unfinished_claims=tools.settings.submission_max_attempts
            )
        )
    claimed = await claim(database, approved)

    assert await stop_after_too_many_attempts(claimed, database=database, settings=tools.settings)
    assert (await shown(database, approved)).stop == Stop(reason="page_failed")


async def test_a_browser_that_does_not_run_costs_no_attempt(
    database: Database, tools: SendingTools, approved: WantedJob
) -> None:
    await put_back(await claim(database, approved), database=database, settings=tools.settings)

    record = await only(database)
    assert (record.state, record.unfinished_claims) == ("approved", 0)
    assert await to_send(database) == []


async def test_a_failure_after_the_click_changes_nothing(
    database: Database, tools: SendingTools, approved: WantedJob, employer: Employer
) -> None:
    claimed = await attempt(tools, approved)

    await record_failed_attempt(claimed, database=database, settings=tools.settings)

    assert (await only(database)).state == "sent"


@pytest.fixture
async def told(database: Database, account_id: UUID) -> Told:
    await save(database, account_id, AlertedBrowser(), uuid4())

    async def is_planned() -> bool:
        async with database.unit_of_work() as session:
            return await session.scalar(select(WaitingAlertRecord.subscription_id)) is not None

    return is_planned


@pytest.mark.parametrize("reply", [(404, Answer()), (200, REFUSAL), (200, None)], ids=str)
async def test_the_person_is_told_what_became_of_an_application_that_did_not_arrive(
    tools: SendingTools,
    approved: WantedJob,
    employer: Employer,
    told: Told,
    reply: tuple[int, Answer | None],
) -> None:
    employer.status, employer.practice.answer = reply
    await attempt(tools, approved)

    assert await told()


async def test_an_attempt_that_is_repeated_and_what_arrived_are_not_told(
    database: Database, tools: SendingTools, approved: WantedJob, told: Told
) -> None:
    claimed = await claim(database, approved)
    await record_failed_attempt(claimed, database=database, settings=tools.settings)
    await end_lease_of_approved(database)
    await attempt(tools, approved)

    assert (await only(database)).state == "sent"
    assert not await told()
