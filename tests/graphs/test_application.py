import asyncio
from collections import Counter
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import TypeAdapter
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from applywell.clients.chat_model import (
    AiNotConfiguredError,
    InvalidModelAnswerError,
    ModelProviderError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.db.agent_state import set_paused
from applywell.db.applications import (
    applications_to_prepare,
    claim_application,
    finish_preparation,
    put_back_failed_preparation,
)
from applywell.db.connection import Database
from applywell.db.models import (
    ApplicationAnswerRecord,
    ApplicationFormRecord,
    ApplicationRecord,
    EventRecord,
    JobPostingRecord,
)
from applywell.db.profile_facts import delete_fact, save_user_fact
from applywell.graphs.application import PreparationContext, prepare_application
from applywell.schemas.application_answers import (
    Answered,
    ForThePerson,
    LeftEmpty,
    QuestionOutcome,
    Suggestion,
    TextAnswer,
)
from applywell.schemas.application_forms import Question, UnreadableQuestion
from applywell.schemas.applications import ApplicationClaim, WantedJob
from applywell.schemas.career import Job as CareerJob
from applywell.schemas.llm import Provider
from applywell.schemas.profile import FactValue, FullName, Residence, WorkEligibility
from applywell.services.job_decisions import decide_on_job
from applywell.services.preparation_waits import (
    PreparationProblem,
    may_ask_the_model,
    put_back_after,
    put_back_broken,
)
from tests.conftest import add_account, database_time
from tests.db.test_connection import checked_out
from tests.db.test_resumes import keep
from tests.services.application_answers.asking import asked, form
from tests.services.application_answers.test_by_model import drafted, reviewed, text
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_open_jobs import add_board, add_job, decide

TODAY = datetime.now(UTC).date()
LEASE_SECONDS = 60
EMAIL = asked("Email", field="email")
FIRST_NAME = asked("First Name", field="first_name")
HOME = asked("Which city do you live in?", field="question_home")
NEAR = asked("Which site is nearest to you?", field="question_near")
WHY = asked("Why this job?", field="question_why")
AUSTIN = Residence(city="Austin", country="US")
# The lines the model sees: 1 how the job was found, 2 the home.
LIVES = 2
QUESTION_OUTCOME: TypeAdapter[QuestionOutcome] = TypeAdapter(QuestionOutcome)


@pytest.fixture
def ai(monkeypatch: pytest.MonkeyPatch, required_environment: None) -> Settings:
    monkeypatch.setenv("LLM_MODEL", "groq:openai/gpt-oss-120b")
    monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    return Settings()


async def ask_in_form(
    database: Database, posting_id: UUID, *questions: Question, unreadable: bool | None = False
) -> None:
    asking = form(*questions).model_copy(
        update={
            "unreadable": (
                UnreadableQuestion(
                    section="application",
                    id="new",
                    label="New",
                    required=unreadable,
                    reason="unknown",
                ),
            )
        }
    )
    async with database.unit_of_work() as session:
        await session.merge(
            ApplicationFormRecord(
                posting_id=posting_id,
                form=asking.model_dump(mode="json"),
                read_at=func.now(),
                next_reading_at=None,
                unfinished_claims=0,
            )
        )


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


@pytest.fixture
async def job(database: Database, account_id: UUID, board_id: UUID) -> WantedJob:
    posting_id = await add_job(database, board_id, "Gardener")
    await ask_in_form(database, posting_id, EMAIL)
    await decide(database, account_id, posting_id, "apply")
    return WantedJob(account_id=account_id, posting_id=posting_id)


async def due(database: Database, limit: int = 10) -> list[WantedJob]:
    async with database.unit_of_work() as session:
        return list(await applications_to_prepare(session, limit))


async def try_claim(database: Database, job: WantedJob) -> ApplicationClaim | None:
    async with database.unit_of_work() as session:
        return await claim_application(session, job, LEASE_SECONDS)


async def claim(database: Database, job: WantedJob) -> ApplicationClaim:
    claimed = await try_claim(database, job)
    assert claimed is not None
    return claimed


async def prepare(
    database: Database, settings: Settings, job: WantedJob, *, with_model: bool = True
) -> None:
    context = PreparationContext(database, settings, TODAY, with_model)
    await prepare_application(await claim(database, job), context)


async def state(fact: FactValue, database: Database, job: WantedJob) -> UUID:
    async with database.unit_of_work() as session:
        return (await save_user_fact(session, job.account_id, fact)).id


async def stored(database: Database) -> ApplicationRecord:
    async with database.unit_of_work() as session:
        return (await session.scalars(select(ApplicationRecord))).one()


async def answers(database: Database) -> dict[str, dict[str, object]]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(ApplicationAnswerRecord))
        return {record.question_id: record.outcome for record in records}


async def outcomes(database: Database) -> dict[str, object]:
    return {name: answer["outcome"] for name, answer in (await answers(database)).items()}


async def suggested_words(database: Database, name: str = "question_near") -> str | None:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(ApplicationAnswerRecord))
        [kept] = [
            QUESTION_OUTCOME.validate_python(one.outcome)
            for one in records
            if one.question_id == name
        ]
    assert isinstance(kept, ForThePerson | LeftEmpty)
    match kept.suggestion:
        case Suggestion(value=TextAnswer(text=words)):
            return words
        case _:
            return None


async def end_wait(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationRecord).values(next_step_at=func.now(), leased_until=None)
        )


async def seconds_to_wait(database: Database) -> float:
    next_step_at = (await stored(database)).next_step_at
    assert next_step_at is not None
    return (next_step_at - await database_time(database)).total_seconds()


async def test_a_job_is_due_once_it_is_wanted_and_its_form_is_read(
    database: Database, account_id: UUID, board_id: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    await decide(database, account_id, posting_id, "apply")
    assert await due(database) == []

    await ask_in_form(database, posting_id, EMAIL)
    assert await due(database) == [WantedJob(account_id=account_id, posting_id=posting_id)]

    await decide(database, account_id, posting_id, "skip")
    assert await due(database) == []


async def test_the_earliest_wish_comes_first_and_the_limit_holds(
    database: Database, board_id: UUID, job: WantedJob
) -> None:
    other = await add_job(database, board_id, "Florist")
    await ask_in_form(database, other, EMAIL)
    await decide(database, job.account_id, other, "apply")

    assert [one.posting_id for one in await due(database)] == [job.posting_id, other]
    assert await due(database, limit=1) == [job]


async def test_nothing_is_prepared_while_the_person_has_paused(
    database: Database, job: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await set_paused(session, job.account_id, paused=True)

    assert await due(database) == []
    assert await try_claim(database, job) is None


async def test_nothing_is_prepared_for_a_closed_job(database: Database, job: WantedJob) -> None:
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(closed_at=func.now()))

    assert await due(database) == []
    assert await try_claim(database, job) is None


async def test_only_one_of_two_claims_at_once_gets_the_application(
    database: Database, job: WantedJob
) -> None:
    claims = await asyncio.gather(*(try_claim(database, job) for _ in range(4)))

    assert sum(one is not None for one in claims) == 1
    assert await due(database) == []


async def test_a_claim_whose_lease_ended_is_taken_over_and_the_late_one_writes_nothing(
    database: Database, job: WantedJob
) -> None:
    late = await claim(database, job)
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationRecord).values(next_step_at=func.now(), leased_until=func.now())
        )
    assert await due(database) == [job]
    second = await claim(database, job)
    assert (late.attempt, second.attempt) == (1, 2)

    async with database.unit_of_work() as session:
        await finish_preparation(session, late, "k", (), "ready")
        await put_back_failed_preparation(session, late, 0)

    record = await stored(database)
    assert (record.state, record.leased_until) == ("preparing", second.leased_until)


async def test_a_form_that_code_can_answer_is_ready_without_the_model(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    model = use_model()

    await prepare(database, ai, job)

    record = await stored(database)
    assert (record.state, record.next_step_at, record.unfinished_claims) == ("ready", None, 0)
    assert model.prompts == []
    assert (await answers(database))["email"]["origin"] == "account"
    assert await due(database) == []


async def test_what_neither_can_answer_waits_for_the_person(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    optional = asked("Your hobbies?", field="question_hobbies", required=False)
    await ask_in_form(database, job.posting_id, HOME, WHY, optional)
    await state(AUSTIN, database, job)

    await prepare(database, ai, job, with_model=False)

    assert (await stored(database)).state == "needs_you"
    assert await outcomes(database) == {
        "question_home": "answered",
        "question_why": "for_the_person",
        "question_hobbies": "left_empty",
    }


@pytest.mark.parametrize("required", [True, False], ids=["needed", "optional"])
async def test_what_the_model_writes_is_only_suggested(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob, required: bool
) -> None:
    question = NEAR.model_copy(update={"required": required})
    await ask_in_form(database, job.posting_id, question)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))

    await prepare(database, ai, job)

    assert (await stored(database)).state == ("needs_you" if required else "ready")
    assert await suggested_words(database) == "Austin"
    assert "answered" not in (await outcomes(database)).values()


async def test_what_the_model_answered_under_older_rules_becomes_a_suggestion(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)
    before = Answered(
        question_id=NEAR.id, value=TextAnswer(text="Austin, as before"), origin="model"
    )
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationAnswerRecord).values(outcome=before.model_dump(mode="json"))
        )
        await session.execute(
            update(ApplicationRecord).values(state="ready", basis_key="of older rules")
        )
    use_model(drafted(text("Austin", LIVES)), reviewed(True))

    assert await due(database) == [job]
    await prepare(database, ai, job)

    assert (await stored(database)).state == "needs_you"
    assert await suggested_words(database) == "Austin"


async def test_the_employer_and_the_places_of_the_job_decide_about_work_permission(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    question = asked("Are you authorized to work in this country?", "yes_no", field="question_visa")
    named = asked("Are you authorized to work for Example Orchard?", "yes_no", field="question_us")
    await ask_in_form(database, job.posting_id, question, named)
    await state(
        WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False), database, job
    )
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(locations=["Austin, TX"]))

    await prepare(database, ai, job)

    assert set((await outcomes(database)).values()) == {"answered"}


@pytest.mark.parametrize("required", [True, None])
async def test_a_needed_question_that_cannot_be_read_ends_it_without_asking_the_model(
    database: Database,
    ai: Settings,
    use_model: UseModel,
    job: WantedJob,
    required: bool | None,
) -> None:
    model = use_model()
    await ask_in_form(database, job.posting_id, EMAIL, HOME, unreadable=required)

    await prepare(database, ai, job)

    assert (await stored(database)).state == "cannot_continue"
    assert model.prompts == []
    assert await due(database) == []


async def test_a_resume_is_asked_for_even_where_the_form_does_not_need_one(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(
        database, job.posting_id, asked("Resume", "file", field="resume", required=False)
    )
    await prepare(database, ai, job)
    assert (await stored(database)).state == "needs_you"

    await keep(database, job.account_id)

    assert await due(database) == [job]
    await prepare(database, ai, job)
    assert (await stored(database)).state == "ready"


async def test_a_new_fact_answers_what_was_open(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, asked("Full name", field="name"))
    await prepare(database, ai, job)
    assert (await stored(database)).state == "needs_you"

    await state(FullName(name="Robin Example"), database, job)

    assert await due(database) == [job]
    await prepare(database, ai, job)
    assert (await stored(database)).state == "ready"
    assert await due(database) == []


async def test_a_change_of_the_profile_asks_the_model_nothing_twice(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR, WHY)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)
    before = await answers(database)
    unasked = use_model()

    await state(CareerJob(employer="Example Farm", title="Gardener"), database, job)
    await prepare(database, ai, job)

    assert unasked.prompts == []
    assert await answers(database) == before


async def test_an_answer_whose_fact_was_corrected_is_worked_out_again(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    await state(Residence(city="Boston", country="US"), database, job)
    use_model(drafted(text("Boston", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    assert await suggested_words(database) == "Boston"


async def test_an_answer_whose_fact_was_removed_does_not_stay(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR)
    fact_id = await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    async with database.unit_of_work() as session:
        await delete_fact(session, job.account_id, fact_id)
    use_model(drafted())
    await prepare(database, ai, job)

    assert await suggested_words(database) is None


async def test_a_fact_corrected_during_the_model_call_makes_the_application_due_again(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR)
    await state(AUSTIN, database, job)
    boston = Residence(city="Boston", country="US")
    use_model(
        drafted(text("Austin", LIVES)),
        reviewed(True),
        meanwhile=lambda: state(boston, database, job),
    )
    await prepare(database, ai, job)
    assert await due(database) == [job]

    use_model(drafted(text("Boston", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    assert await suggested_words(database) == "Boston"
    assert await due(database) == []


async def test_no_connection_is_held_during_a_model_call(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, HOME)
    held: list[int] = []

    async def count() -> None:
        held.append(checked_out(database))

    use_model(drafted(), meanwhile=count)

    await prepare(database, ai, job)

    assert held == [0]


async def test_a_wish_taken_back_during_the_model_call_leaves_nothing(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, HOME)
    use_model(
        drafted(),
        meanwhile=lambda: decide_on_job(job.account_id, job.posting_id, "undo", database=database),
    )

    await prepare(database, ai, job)

    async with database.unit_of_work() as session:
        assert (await session.scalars(select(ApplicationRecord))).all() == []


async def test_a_wish_taken_back_after_the_claim_ends_the_run(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    model = use_model()
    await ask_in_form(database, job.posting_id, HOME)
    claimed = await claim(database, job)
    await decide_on_job(job.account_id, job.posting_id, "undo", database=database)

    await prepare_application(claimed, PreparationContext(database, ai, TODAY, True))

    assert model.prompts == []


async def test_a_repeated_yes_keeps_the_application_and_one_after_a_reopening_starts_afresh(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await prepare(database, ai, job)
    first = (await stored(database)).id
    await decide(database, job.account_id, job.posting_id, "apply")
    assert (await stored(database)).id == first

    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(reopened_at=func.clock_timestamp()))
    assert await try_claim(database, job) is None
    await decide(database, job.account_id, job.posting_id, "apply")

    assert await due(database) == [job]
    await prepare(database, ai, job)
    assert (await stored(database)).id != first


async def test_each_account_has_its_own_application_and_hears_only_of_that(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    other = job.model_copy(update={"account_id": await add_account(database, "other@example.com")})
    await decide(database, other.account_id, job.posting_id, "apply")
    await prepare(database, ai, job)

    assert await due(database) == [other]
    async with database.unit_of_work() as session:
        events = await session.scalars(
            select(EventRecord).where(EventRecord.kind == "applications_changed")
        )
        heard = Counter(event.account_id for event in events)
        assert heard == {
            job.account_id: len(("decided", "prepared")),
            other.account_id: len(("decided",)),
        }


async def test_without_the_model_its_questions_go_to_the_person(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    model = use_model()
    await ask_in_form(database, job.posting_id, HOME)

    await prepare(database, ai, job, with_model=False)

    assert model.prompts == []
    assert await outcomes(database) == {"question_home": "for_the_person"}


async def fail_with(
    error: PreparationProblem, claimed: ApplicationClaim, database: Database, settings: Settings
) -> None:
    await put_back_after(error, claimed, database=database, settings=settings)


@pytest.mark.parametrize(
    ("error", "seconds"),
    [
        (QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, 300.0), 300),
        (QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, 2.0), 60),
        (QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, None), 900),
        (AiNotConfiguredError(), 900),
        (ModelProviderError(Provider.GROQ, "InternalServerError", 503, None), 900),
    ],
    ids=["stated wait", "short wait", "unknown wait", "no AI", "outage"],
)
async def test_an_ai_that_cannot_serve_costs_no_attempt(
    database: Database,
    ai: Settings,
    job: WantedJob,
    error: PreparationProblem,
    seconds: float,
) -> None:
    await fail_with(error, await claim(database, job), database, ai)

    record = await stored(database)
    assert (record.state, record.leased_until, record.unfinished_claims) == ("preparing", None, 0)
    assert await seconds_to_wait(database) == pytest.approx(seconds, abs=5)


@pytest.mark.parametrize(
    "error",
    [
        InvalidModelAnswerError("made up"),
        ModelProviderError(Provider.GROQ, "BadRequestError", 400, None),
    ],
    ids=["invalid answer", "refused call"],
)
async def test_after_too_many_bad_answers_the_model_is_left_out(
    database: Database, ai: Settings, job: WantedJob, error: PreparationProblem
) -> None:
    waits = []
    for _ in range(ai.application_max_attempts):
        claimed = await claim(database, job)
        assert may_ask_the_model(claimed, ai)
        await fail_with(error, claimed, database, ai)
        waits.append(round(await seconds_to_wait(database), -1))
        await end_wait(database)

    assert waits == [60, 120, 240]
    assert not may_ask_the_model(await claim(database, job), ai)


async def test_a_defect_that_stays_is_tried_again_at_the_longest_wait(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    claimed = await claim(database, job)

    await put_back_broken(claimed.model_copy(update={"attempt": 4}), database=database, settings=ai)

    assert await seconds_to_wait(database) == pytest.approx(900, abs=5)


@pytest.mark.parametrize(
    "values",
    [
        {"state": "sent"},
        {"state": "ready"},
        {"next_step_at": None},
        {"unfinished_claims": 0},
        {"unfinished_claims": -1, "leased_until": None},
    ],
    ids=["unknown state", "due though ready", "never due", "lease without claim", "below zero"],
)
async def test_an_impossible_application_is_refused(
    database: Database, job: WantedJob, values: dict[str, object]
) -> None:
    await claim(database, job)

    with pytest.raises(IntegrityError):
        async with database.unit_of_work() as session:
            await session.execute(update(ApplicationRecord).values(values))


async def test_a_job_nobody_decided_on_cannot_be_claimed(
    database: Database, job: WantedJob
) -> None:
    assert await try_claim(database, job.model_copy(update={"posting_id": uuid4()})) is None
