import asyncio
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import (
    ApplicationAnswerRecord,
    ApplicationRecord,
    EventRecord,
    GivenAnswerRecord,
    JobPostingRecord,
)
from applywell.db.submissions import approve
from applywell.schemas.application_answers import (
    Answered,
    PersonAnswer,
    TextAnswer,
)
from applywell.schemas.application_forms import AnswerField, Question
from applywell.schemas.applications import WantedApplication, WantedJob
from applywell.schemas.autopilot import CompanyLimit
from applywell.schemas.profile import FullName, Residence
from applywell.services.applications import (
    AnswersGiven,
    ApplicationNotFoundError,
    ApplicationView,
    ProfileChangedError,
    answer_questions,
    forget_answer_for_all_jobs,
    list_answers_for_all_jobs,
    list_applications,
    read_application,
)
from tests.conftest import add_account
from tests.db.test_resume_facts import upload
from tests.graphs.test_application import (
    AUSTIN,
    EMAIL,
    HOME,
    LIVES,
    NEAR,
    TODAY,
    WHY,
    ai,
    answers,
    ask_in_form,
    board_id,
    due,
    job,
    outcomes,
    prepare,
    state,
    stored,
)
from tests.services.application_answers.asking import asked
from tests.services.application_answers.test_by_model import drafted, reviewed, text
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_open_jobs import add_job, decide

__all__ = ["ai", "board_id", "job"]

COMPANY_LIMIT = CompanyLimit(applications=2, days=30)
PRONOUNS = asked("Pronouns", field="question_pronouns")
SHIRT = asked("Shirt size", field="question_shirt")


async def view(database: Database, job: WantedJob) -> ApplicationView:
    return await read_application(job.account_id, job.posting_id, database=database)


async def listed(database: Database, account_id: UUID) -> list[WantedApplication]:
    return list(await list_applications(account_id, database=database))


async def answer(
    database: Database,
    job: WantedJob,
    *,
    keep: bool = False,
    seen: str | None = None,
    **given: str | None,
) -> None:
    said: dict[str, PersonAnswer | None] = {
        name: None if words is None else TextAnswer(text=words) for name, words in given.items()
    }
    await answer_questions(
        job,
        AnswersGiven(
            said,
            TODAY,
            seen or (await view(database, job)).profile_version,
            frozenset(given) if keep else frozenset(),
        ),
        company_limit=COMPANY_LIMIT,
        database=database,
    )


@pytest.fixture
async def other_job(database: Database, board_id: UUID, job: WantedJob) -> WantedJob:
    posting_id = await add_job(database, board_id, "Florist")
    await decide(database, job.account_id, posting_id, "apply")
    return WantedJob(account_id=job.account_id, posting_id=posting_id)


async def test_every_wanted_job_is_listed_however_far_it_has_come(
    database: Database, ai: Settings, job: WantedJob, other_job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL, PRONOUNS, WHY)
    await prepare(database, ai, job, with_model=False)

    latest, first = await listed(database, job.account_id)

    assert (latest.title, latest.state, latest.open_questions) == ("Florist", None, 0)
    assert (first.title, first.company) == ("Gardener", "Example Orchard")
    assert (first.state, first.open_questions, first.still_open) == ("needs_you", 2, True)


async def test_a_job_that_closed_is_still_listed_and_says_so(
    database: Database, job: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(closed_at=func.now()))

    [closed] = await listed(database, job.account_id)

    assert not closed.still_open


async def test_nobody_sees_or_answers_for_another_account(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await prepare(database, ai, job)
    stranger = await add_account(database, "other@example.com")
    theirs = job.model_copy(update={"account_id": stranger})

    assert await listed(database, stranger) == []
    with pytest.raises(ApplicationNotFoundError):
        await view(database, theirs)
    with pytest.raises(ApplicationNotFoundError):
        await answer(database, theirs, email="mine@example.com")


async def test_a_job_that_is_not_wanted_has_no_application(
    database: Database, job: WantedJob
) -> None:
    with pytest.raises(ApplicationNotFoundError):
        await view(database, job.model_copy(update={"posting_id": uuid4()}))


async def test_an_application_whose_form_is_not_read_has_no_questions_yet(
    database: Database, other_job: WantedJob
) -> None:
    waiting = await view(database, other_job)

    assert (waiting.wanted.state, waiting.questions) == (None, ())
    with pytest.raises(ApplicationNotFoundError):
        await answer(database, other_job, question_pronouns="they/them")


async def test_an_answer_is_shown_with_the_facts_it_rests_on(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    hidden = asked("Latitude", "hidden", field="latitude")
    await ask_in_form(database, job.posting_id, HOME, NEAR, hidden)
    fact_id = await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    known, suggested = (await view(database, job)).questions

    assert (known.question, suggested.question) == (HOME, NEAR)
    for shown in (known, suggested):
        assert [(fact.id, fact.value) for fact in shown.facts] == [(fact_id, AUSTIN)]


async def test_a_suggestion_that_the_person_takes_is_their_own_answer(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, NEAR)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))
    await prepare(database, ai, job)

    await answer(database, job, question_near="Austin")
    await state(Residence(city="Boston", country="US"), database, job)
    await prepare(database, ai, job)

    kept = (await answers(database))["question_near"]
    assert (kept["origin"], kept["value"]) == ("person", {"kind": "text", "text": "Austin"})
    assert (await stored(database)).state == "ready"


async def test_a_question_that_cannot_be_read_is_named(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL, unreadable=None)
    await prepare(database, ai, job)

    assert (await view(database, job)).unreadable == ("New",)


async def test_the_last_answer_makes_the_application_ready(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, PRONOUNS, WHY)
    await prepare(database, ai, job, with_model=False)

    await answer(database, job, question_pronouns="they/them")
    assert (await stored(database)).state == "needs_you"
    await answer(database, job, question_why="The trees.")

    assert (await stored(database)).state == "ready"
    assert await due(database) == []
    async with database.unit_of_work() as session:
        kinds = (await session.scalars(select(EventRecord.kind))).all()
    assert kinds.count("applications_changed") == len(("decided", "prepared", "one", "the other"))


async def test_what_the_person_said_outlives_a_change_of_something_else(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    hobbies = asked("Hobbies", field="question_hobbies", required=False)
    await ask_in_form(database, job.posting_id, HOME, EMAIL, hobbies)
    await prepare(database, ai, job, with_model=False)
    await answer(
        database, job, question_home="Dallas", email="work@example.com", question_hobbies=None
    )
    said = await answers(database)

    await state(FullName(name="Robin Example"), database, job)
    await prepare(database, ai, job)

    assert await answers(database) == said
    assert said["email"]["value"] == {"kind": "text", "text": "work@example.com"}
    assert said["question_hobbies"]["by_the_person"] is True


async def test_an_answer_is_asked_for_again_when_its_part_of_the_profile_has_changed(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    town = asked("Town", field="question_town")
    await state(AUSTIN, database, job)
    await ask_in_form(database, job.posting_id, town, PRONOUNS)
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, question_town="Austin", question_pronouns="they/them")

    await state(Residence(city="Dallas", country="US"), database, job)
    await prepare(database, ai, job, with_model=False)

    assert await outcomes(database) == {
        "question_town": "for_the_person",
        "question_pronouns": "answered",
    }


async def test_nothing_is_saved_that_was_answered_beside_another_profile(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await state(AUSTIN, database, job)
    await ask_in_form(database, job.posting_id, asked("Town", field="question_town"))
    await prepare(database, ai, job, with_model=False)
    seen = (await view(database, job)).profile_version
    await state(Residence(city="Dallas", country="US"), database, job)

    with pytest.raises(ProfileChangedError):
        await answer(database, job, keep=True, seen=seen, question_town="Austin")

    assert await outcomes(database) == {"question_town": "for_the_person"}
    assert await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database) == ()


@pytest.mark.parametrize("keep", [True, False])
async def test_a_ready_application_is_prepared_again_when_an_answer_in_it_has_run_out(
    database: Database, ai: Settings, job: WantedJob, *, keep: bool
) -> None:
    await ask_in_form(database, job.posting_id, asked("Notice period", field="question_notice"))
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, keep=keep, question_notice="4 weeks")
    if keep:
        async with database.unit_of_work() as session:
            await session.execute(delete(ApplicationAnswerRecord))
            await session.execute(update(ApplicationRecord).values(basis_key="another"))
        await prepare(database, ai, job, with_model=False)
    assert await due(database) == []
    async with database.unit_of_work() as session:
        assert await approve(session, job)

    async with database.unit_of_work() as session:
        yesterday = TODAY - timedelta(days=1)
        await session.execute(update(ApplicationAnswerRecord).values(counts_until=yesterday))
        await session.execute(update(GivenAnswerRecord).values(counts_until=yesterday))

    async with database.unit_of_work() as session:
        assert not await approve(session, job)
    assert await due(database) == [job]
    await prepare(database, ai, job, with_model=False)
    assert await outcomes(database) == {"question_notice": "for_the_person"}
    assert await due(database) == []


@pytest.mark.parametrize("until", [None, TODAY + timedelta(days=90)])
async def test_an_answer_stored_by_other_rules_is_asked_for_again(
    database: Database, ai: Settings, job: WantedJob, until: date | None
) -> None:
    await ask_in_form(
        database, job.posting_id, asked("When can you start?", field="question_start")
    )
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, question_start="On 1 April")
    async with database.unit_of_work() as session:
        await session.execute(update(ApplicationAnswerRecord).values(counts_until=until))
        await session.execute(update(ApplicationRecord).values(basis_key="other rules"))

    await prepare(database, ai, job, with_model=False)

    assert await outcomes(database) == {"question_start": "for_the_person"}


async def test_a_question_left_empty_on_purpose_does_not_run_out(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    notice = asked("Notice period", field="question_notice", required=False)
    await ask_in_form(database, job.posting_id, notice)
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, question_notice=None)

    async with database.unit_of_work() as session:
        [until] = await session.scalars(select(ApplicationAnswerRecord.counts_until))
    assert until is None


async def test_a_first_day_that_has_passed_is_asked_for_again(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    start = asked("Earliest start", "date", field="question_start")
    await ask_in_form(database, job.posting_id, start)
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, question_start=TODAY.isoformat())

    async with database.unit_of_work() as session:
        assert await session.scalar(select(ApplicationAnswerRecord.counts_until)) == TODAY


async def test_an_answer_given_during_the_preparation_is_not_lost(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, HOME)
    use_model(drafted(), meanwhile=lambda: answer(database, job, question_home="Dallas"))

    await prepare(database, ai, job)

    assert await due(database) == [job]
    use_model()
    await prepare(database, ai, job)
    assert (await stored(database)).state == "ready"
    assert (await answers(database))["question_home"]["origin"] == "person"


async def test_two_answers_at_once_are_both_kept(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, PRONOUNS, WHY)
    await prepare(database, ai, job, with_model=False)

    await asyncio.gather(
        answer(database, job, question_pronouns="they/them"),
        answer(database, job, question_why="The trees."),
    )

    assert (await stored(database)).state == "ready"


async def test_an_answer_for_all_jobs_settles_the_others(
    database: Database, ai: Settings, job: WantedJob, other_job: WantedJob
) -> None:
    for one in (job, other_job):
        await ask_in_form(database, one.posting_id, PRONOUNS)
        await prepare(database, ai, one, with_model=False)
    assert await due(database) == []

    await answer(database, job, keep=True, question_pronouns="they/them")
    for one in await due(database):
        await prepare(database, ai, one)

    assert {one.state for one in await listed(database, job.account_id)} == {"ready"}
    [recalled] = (await view(database, other_job)).questions
    assert recalled.outcome == Answered(
        question_id="question_pronouns", value=TextAnswer(text="they/them"), origin="given_before"
    )
    assert await due(database) == []


async def test_an_answer_for_all_jobs_is_asked_again_once_the_profile_has_changed(
    database: Database, ai: Settings, job: WantedJob, other_job: WantedJob
) -> None:
    town = asked("Town", field="question_town")
    await state(AUSTIN, database, job)
    for one in (job, other_job):
        await ask_in_form(database, one.posting_id, town)
        await prepare(database, ai, one, with_model=False)
    await answer(database, job, keep=True, question_town="Austin")
    await prepare(database, ai, other_job, with_model=False)
    [used] = (await view(database, other_job)).questions

    await state(Residence(city="Leeds", country="GB"), database, job)
    await prepare(database, ai, other_job, with_model=False)
    [asked_again] = (await view(database, other_job)).questions
    [kept] = await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database)
    await answer(database, other_job, keep=True, question_town="Leeds")
    [renewed] = await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database)

    assert isinstance(used.outcome, Answered)
    assert used.outcome.origin == "given_before"
    assert asked_again.outcome.outcome == "for_the_person"
    assert (kept.still_counts, renewed.still_counts) == (False, True)


async def test_an_answer_for_one_job_only_stays_there(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, PRONOUNS, WHY)
    await prepare(database, ai, job, with_model=False)

    await answer(database, job, question_pronouns="they/them")
    await answer(database, job, keep=True, question_why="The trees.")

    assert await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database) == ()


async def test_the_last_answer_can_be_approved_at_once_though_it_counts_for_all_jobs(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, PRONOUNS)
    await prepare(database, ai, job, with_model=False)

    await answer(database, job, keep=True, question_pronouns="they/them")

    assert not (await view(database, job)).wanted.is_outdated
    assert await due(database) == []
    async with database.unit_of_work() as session:
        assert await approve(session, job)


async def test_answers_for_all_jobs_given_one_by_one_do_not_make_their_application_outdated(
    database: Database, ai: Settings, job: WantedJob, other_job: WantedJob
) -> None:
    for one in (job, other_job):
        await ask_in_form(database, one.posting_id, PRONOUNS, SHIRT)
        await prepare(database, ai, one, with_model=False)

    await answer(database, job, keep=True, question_pronouns="they/them")
    after_the_first = await due(database)
    await answer(database, job, keep=True, question_shirt="M")

    assert after_the_first == [other_job]
    assert not (await view(database, job)).wanted.is_outdated
    async with database.unit_of_work() as session:
        assert await approve(session, job)


async def test_an_answer_for_all_jobs_hides_no_other_change(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await ask_in_form(database, job.posting_id, PRONOUNS)
    await prepare(database, ai, job, with_model=False)
    await upload(database, job.account_id)

    await answer(database, job, keep=True, question_pronouns="they/them")

    assert (await view(database, job)).wanted.state == "preparing"
    assert await due(database) == [job]
    async with database.unit_of_work() as session:
        assert not await approve(session, job)


async def test_a_changed_or_forgotten_answer_follows_where_it_was_used(
    database: Database, ai: Settings, job: WantedJob, other_job: WantedJob
) -> None:
    for one in (job, other_job):
        await ask_in_form(database, one.posting_id, PRONOUNS)
        await prepare(database, ai, one, with_model=False)
    await answer(database, job, keep=True, question_pronouns="they/them")
    await prepare(database, ai, other_job, with_model=False)

    await answer(database, job, keep=True, question_pronouns="she/her")
    await prepare(database, ai, other_job, with_model=False)
    [changed] = (await view(database, other_job)).questions
    assert isinstance(changed.outcome, Answered)
    assert changed.outcome.value == TextAnswer(text="she/her")

    [kept] = await list_answers_for_all_jobs(job.account_id, today=TODAY, database=database)
    await forget_answer_for_all_jobs(job.account_id, kept.given.question_key, database=database)
    await prepare(database, ai, other_job, with_model=False)
    [forgotten] = (await view(database, other_job)).questions
    assert forgotten.outcome.outcome == "for_the_person"
    async with database.unit_of_work() as session:
        kinds = (await session.scalars(select(EventRecord.kind))).all()
    assert kinds.count("profile_changed") == 1


@pytest.mark.parametrize(
    ("alternatives", "expected"),
    [((), "cannot_continue"), ((AnswerField(id="text", kind="long_text"),), "needs_you")],
    ids=["file only", "or text"],
)
async def test_a_needed_file_can_only_be_answered_in_words(
    database: Database,
    ai: Settings,
    job: WantedJob,
    alternatives: tuple[AnswerField, ...],
    expected: str,
) -> None:
    letter = asked("Cover letter", "file", field="cover_letter")
    question: Question = letter.model_copy(update={"alternatives": alternatives})
    await ask_in_form(database, job.posting_id, question)

    await prepare(database, ai, job)

    assert (await stored(database)).state == expected


async def test_an_unknown_question_changes_nothing(
    database: Database, ai: Settings, job: WantedJob
) -> None:
    await prepare(database, ai, job)

    await answer(database, job, made_up="words")

    assert await outcomes(database) == {"email": "answered"}
    async with database.unit_of_work() as session:
        assert await session.scalar(select(ApplicationRecord.state)) == "ready"
