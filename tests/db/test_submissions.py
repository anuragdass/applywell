import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import delete, func, select, update

from applywell.config import Settings
from applywell.db.accounts import change_address
from applywell.db.agent_state import set_paused
from applywell.db.applications import list_wanted
from applywell.db.connection import Database
from applywell.db.models import (
    AccountRecord,
    ApplicationAnswerRecord,
    ApplicationRecord,
    EventRecord,
    JobDecisionRecord,
    JobPostingRecord,
    SubmissionRecord,
)
from applywell.db.submission_guard import lock_applications
from applywell.db.submissions import (
    begin_sending,
    claim_submission,
    end_interrupted_sendings,
    end_sending,
    load_submission,
    put_back_submission,
    reopen_sending,
    stop_submission,
    submissions_to_send,
)
from applywell.schemas.application_answers import TextAnswer
from applywell.schemas.applications import WantedApplication, WantedJob
from applywell.schemas.form_entries import EntryProblem
from applywell.schemas.job_decisions import DecisionAction
from applywell.schemas.profile import FullName
from applywell.schemas.submission_states import SendingOutcome, Stop
from applywell.schemas.submissions import SentAnswers, SubmissionClaim
from applywell.services.applications import (
    AnswersGiven,
    ApplicationNotFoundError,
    ApplicationSentError,
    answer_questions,
    approve_application,
    forget_applied_by_hand,
    read_application,
    record_applied_by_hand,
    settle_unconfirmed,
    withdraw_approval,
)
from applywell.services.job_decisions import decide_on_job
from tests.conftest import (
    add_account,
    count_blocked_on_a_lock,
    eventually,
    is_blocked_on_a_lock,
)
from tests.db.test_job_decisions import act
from tests.graphs.test_application import (
    EMAIL,
    LEASE_SECONDS,
    TODAY,
    ai,
    ask_in_form,
    board_id,
    due,
    job,
    prepare,
    state,
    try_claim,
)
from tests.services.application_answers.asking import form
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_applications import COMPANY_LIMIT
from tests.services.test_open_jobs import add_job, decide

__all__ = ["ai", "board_id", "job"]

PER_DAY = 10
SENT = SentAnswers(form=form(EMAIL), settled=(), facts=(), resume_name=None)
CAPTCHA = Stop(reason="captcha")

type Ready = Callable[[str], Awaitable[WantedJob]]


@pytest.fixture
def ready(
    database: Database, ai: Settings, use_model: UseModel, account_id: UUID, board_id: UUID
) -> Ready:
    async def prepared(title: str) -> WantedJob:
        use_model()
        posting_id = await add_job(database, board_id, title)
        await ask_in_form(database, posting_id, EMAIL)
        await decide(database, account_id, posting_id, "apply")
        wanted = WantedJob(account_id=account_id, posting_id=posting_id)
        await prepare(database, ai, wanted)
        return wanted

    return prepared


@pytest.fixture
async def approved(database: Database, ready: Ready) -> WantedJob:
    wanted = await ready("Gardener")
    assert await approve_as_shown(database, wanted)
    return wanted


async def approve_as_shown(
    database: Database, wanted: WantedJob, *, attended: bool = False
) -> bool:
    try:
        view = await read_application(wanted.account_id, wanted.posting_id, database=database)
    except ApplicationNotFoundError:
        return False
    return await approve_application(
        wanted, seen=view.version, attended=attended, database=database
    )


async def to_send(database: Database, *, limit: int = 10, per_day: int = PER_DAY) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await submissions_to_send(session, limit=limit, per_day=per_day))


async def records(database: Database) -> list[SubmissionRecord]:
    async with database.unit_of_work() as session:
        found = await session.scalars(select(SubmissionRecord).order_by(SubmissionRecord.id))
        return list(found)


async def only(database: Database) -> SubmissionRecord:
    [record] = await records(database)
    return record


async def try_submission(
    database: Database, submission_id: UUID, *, per_day: int = PER_DAY
) -> SubmissionClaim | None:
    async with database.unit_of_work() as session:
        return await claim_submission(
            session, submission_id, lease_seconds=LEASE_SECONDS, per_day=per_day
        )


async def claim(database: Database, wanted: WantedJob) -> SubmissionClaim:
    [record] = [one for one in await records(database) if one.posting_id == wanted.posting_id]
    claimed = await try_submission(database, record.id)
    assert claimed is not None
    return claimed


async def begin(database: Database, claimed: SubmissionClaim, *, per_day: int = PER_DAY) -> bool:
    async with database.unit_of_work() as session:
        return await begin_sending(session, claimed, SENT, per_day=per_day)


async def end(database: Database, claimed: SubmissionClaim, outcome: SendingOutcome | Stop) -> None:
    async with database.unit_of_work() as session:
        await end_sending(session, claimed, outcome)


async def send(database: Database, wanted: WantedJob) -> SubmissionClaim:
    claimed = await claim(database, wanted)
    assert await begin(database, claimed)
    await end(database, claimed, "sent")
    return claimed


async def is_loaded(database: Database, claimed: SubmissionClaim) -> bool:
    async with database.unit_of_work() as session:
        return await load_submission(session, claimed) is not None


async def end_lease(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(SubmissionRecord).values(next_step_at=func.now(), leased_until=func.now())
        )


async def end_lease_of_approved(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(SubmissionRecord)
            .where(SubmissionRecord.state == "approved")
            .values(next_step_at=func.now(), leased_until=None)
        )


async def shown(database: Database, wanted: WantedJob) -> WantedApplication:
    async with database.unit_of_work() as session:
        [found] = await list_wanted(session, wanted.account_id, only=wanted.posting_id)
        return found


async def test_an_approved_application_is_due_and_carries_all_that_is_sent(
    database: Database, approved: WantedJob
) -> None:
    [submission_id] = await to_send(database)
    claimed = await claim(database, approved)

    async with database.unit_of_work() as session:
        basis = await load_submission(session, claimed)

    assert claimed.submission_id == submission_id
    assert (claimed.posting_id, claimed.attempt) == (approved.posting_id, 1)
    assert basis is not None
    assert (basis.board.name, basis.form.questions, basis.resume) == (
        "example-orchard",
        (EMAIL,),
        None,
    )
    assert [one.outcome.question_id for one in basis.settled] == ["email"]
    assert (await shown(database, approved)).submission == "approved"


async def test_nothing_is_sent_without_an_approval(database: Database, ready: Ready) -> None:
    wanted = await ready("Gardener")

    assert await to_send(database) == []
    assert (await shown(database, wanted)).submission is None


async def test_an_application_that_is_not_ready_cannot_be_approved(
    database: Database, job: WantedJob
) -> None:
    assert not await approve_as_shown(database, job)
    assert await try_claim(database, job) is not None
    assert not await approve_as_shown(database, job)
    assert await records(database) == []


async def test_an_application_older_than_the_profile_cannot_be_approved(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    await state(FullName(name="Someone Else"), database, wanted)

    assert not await approve_as_shown(database, wanted)


async def test_nobody_approves_for_another_person(database: Database, ready: Ready) -> None:
    wanted = await ready("Gardener")
    stranger = await add_account(database, "stranger@example.com")

    foreign = WantedJob(account_id=stranger, posting_id=wanted.posting_id)

    assert not await approve_as_shown(database, foreign)


async def test_a_second_approval_changes_nothing(database: Database, approved: WantedJob) -> None:
    claimed = await claim(database, approved)

    assert not await approve_as_shown(database, approved)
    assert (await only(database)).leased_until == claimed.leased_until


async def test_approving_is_told_to_open_pages(database: Database, ready: Ready) -> None:
    wanted = await ready("Gardener")
    async with database.unit_of_work() as session:
        before = await session.scalar(select(func.count()).select_from(EventRecord))
    await approve_as_shown(database, wanted)

    async with database.unit_of_work() as session:
        kinds = list(await session.scalars(select(EventRecord.kind).order_by(EventRecord.id)))
    assert kinds[before:] == ["applications_changed"]


async def test_only_one_of_many_claims_at_once_gets_it(
    database: Database, approved: WantedJob
) -> None:
    submission_id = (await only(database)).id

    claims = await asyncio.gather(*(try_submission(database, submission_id) for _ in range(4)))

    assert sum(one is not None for one in claims) == 1
    assert await to_send(database) == []


async def test_a_claim_that_was_taken_over_can_no_longer_send(
    database: Database, approved: WantedJob
) -> None:
    late = await claim(database, approved)
    await end_lease(database)
    second = await claim(database, approved)

    assert (late.attempt, second.attempt) == (1, 2)
    assert not await is_loaded(database, late)
    assert not await begin(database, late)
    async with database.unit_of_work() as session:
        await stop_submission(session, late, CAPTCHA)
        await put_back_submission(session, late, 0)
    assert (await only(database)).leased_until == second.leased_until
    assert await begin(database, second)


async def test_sending_begins_once(database: Database, approved: WantedJob) -> None:
    claimed = await claim(database, approved)

    begun = await asyncio.gather(*(begin(database, claimed) for _ in range(4)))

    assert sorted(begun) == [False, False, False, True]
    record = await only(database)
    assert (record.state, record.next_step_at, record.leased_until) == ("sending", None, None)
    assert record.sent == SENT.model_dump(mode="json")
    assert record.begun_at is not None


@pytest.mark.parametrize("outcome", ["sent", "unconfirmed"])
async def test_what_was_sent_is_never_sent_again(
    database: Database, approved: WantedJob, outcome: SendingOutcome
) -> None:
    claimed = await claim(database, approved)
    assert await begin(database, claimed)
    await end(database, claimed, outcome)

    assert not await approve_as_shown(database, approved)
    assert await to_send(database) == []
    assert await try_submission(database, claimed.submission_id) is None
    assert not await begin(database, claimed)
    await end(database, claimed, CAPTCHA)
    assert (await shown(database, approved)).submission == outcome


async def test_an_interrupted_sending_is_unconfirmed_and_never_repeated(
    database: Database, approved: WantedJob
) -> None:
    assert await begin(database, await claim(database, approved))

    async def sweep() -> str:
        async with database.unit_of_work() as session:
            await end_interrupted_sendings(session, LEASE_SECONDS)
        return (await only(database)).state

    assert await sweep() == "sending"
    async with database.unit_of_work() as session:
        await session.execute(
            update(SubmissionRecord).values(
                begun_at=func.now() - timedelta(seconds=LEASE_SECONDS + 1)
            )
        )
    assert await sweep() == "unconfirmed"
    assert await to_send(database) == []


async def test_a_refusal_before_or_after_the_click_can_be_approved_again(
    database: Database, approved: WantedJob
) -> None:
    problem = EntryProblem(question_id="email", obstacle="not_taken", asked="Email", offered=())
    async with database.unit_of_work() as session:
        [submission_id] = await submissions_to_send(session, limit=1, per_day=PER_DAY)
    first = await try_submission(database, submission_id)
    assert first is not None
    async with database.unit_of_work() as session:
        await stop_submission(session, first, Stop(reason="page_differs", problems=(problem,)))
    stopped = await shown(database, approved)
    assert (stopped.submission, stopped.stop) == (
        "stopped",
        Stop(reason="page_differs", problems=(problem,)),
    )
    assert await to_send(database) == []

    assert await approve_as_shown(database, approved)
    second = await claim(database, approved)
    assert second.attempt == 1
    assert await begin(database, second)
    await end(database, second, CAPTCHA)
    assert (await shown(database, approved)).stop == CAPTCHA
    assert await approve_as_shown(database, approved)
    assert (await shown(database, approved)).stop is None


async def test_what_is_put_back_waits_and_counts_unless_nothing_went_wrong(
    database: Database, approved: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await put_back_submission(session, await claim(database, approved), 0)
    second = await claim(database, approved)
    assert second.attempt == 2
    async with database.unit_of_work() as session:
        await put_back_submission(session, second, 0, counts=False)
    third = await claim(database, approved)
    assert third.attempt == 2
    async with database.unit_of_work() as session:
        await put_back_submission(session, third, 60)
    assert await to_send(database) == []


async def test_a_pause_stops_what_has_not_been_sent(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    await end_lease(database)
    async with database.unit_of_work() as session:
        await set_paused(session, approved.account_id, paused=True)

    assert await to_send(database) == []
    assert await try_submission(database, claimed.submission_id) is None
    assert not await begin(database, claimed)


async def test_a_pause_in_the_last_moment_stops_the_click(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    async with database.unit_of_work() as session:
        await set_paused(session, approved.account_id, paused=True)

    assert not await begin(database, claimed)


async def test_a_job_that_closed_is_not_applied_to(database: Database, approved: WantedJob) -> None:
    claimed = await claim(database, approved)
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(closed_at=func.now()))

    assert not await begin(database, claimed)


@pytest.mark.parametrize("action", ["undo", "skip"])
async def test_taking_the_yes_back_withdraws_the_approval(
    database: Database, approved: WantedJob, action: DecisionAction
) -> None:
    claimed = await claim(database, approved)
    await decide_on_job(approved.account_id, approved.posting_id, action, database=database)

    assert await records(database) == []
    assert not await begin(database, claimed)
    await decide(database, approved.account_id, approved.posting_id, "apply")
    assert await to_send(database) == []


@pytest.mark.parametrize("action", ["undo", "skip", "apply"])
async def test_a_yes_cannot_be_taken_back_once_it_was_sent(
    database: Database, approved: WantedJob, action: DecisionAction
) -> None:
    await send(database, approved)

    after = await decide_on_job(approved.account_id, approved.posting_id, action, database=database)

    assert after == "applied"
    assert (await shown(database, approved)).submission == "sent"


async def test_a_yes_taken_back_while_the_click_is_recorded_leaves_one_clear_result(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)

    begun, after = await asyncio.gather(
        begin(database, claimed),
        decide_on_job(approved.account_id, approved.posting_id, "undo", database=database),
    )

    assert (begun, after) in ((True, "applied"), (False, "undecided"))
    assert len(await records(database)) == int(begun)


async def profile_version(database: Database, job: WantedJob) -> str:
    view = await read_application(job.account_id, job.posting_id, database=database)
    return view.profile_version


async def test_a_changed_answer_has_to_be_approved_again(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    profile = await profile_version(database, approved)

    await answer_questions(
        approved,
        AnswersGiven({"email": TextAnswer(text="other@example.com")}, TODAY, profile),
        company_limit=COMPANY_LIMIT,
        database=database,
    )

    assert await records(database) == []
    assert not await begin(database, claimed)
    assert await approve_as_shown(database, approved)


async def test_an_answer_cannot_be_changed_once_it_was_sent(
    database: Database, approved: WantedJob
) -> None:
    profile = await profile_version(database, approved)
    await send(database, approved)

    with pytest.raises(ApplicationSentError):
        await answer_questions(
            approved,
            AnswersGiven({"email": TextAnswer(text="other@example.com")}, TODAY, profile),
            company_limit=COMPANY_LIMIT,
            database=database,
        )


async def test_a_changed_profile_withdraws_the_approval_and_prepares_again(
    database: Database, settings: Settings, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    await state(FullName(name="Someone Else"), database, approved)

    assert not await is_loaded(database, claimed)
    assert not await begin(database, claimed)
    assert await due(database) == [approved]
    await prepare(database, settings, approved, with_model=False)
    assert await records(database) == []
    assert not await begin(database, claimed)


async def test_an_answer_that_has_run_out_is_not_sent(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    yesterday = TODAY - timedelta(days=1)
    async with database.unit_of_work() as session:
        await session.execute(update(ApplicationAnswerRecord).values(counts_until=yesterday))

    assert not await is_loaded(database, claimed)
    assert not await begin(database, claimed)
    assert await due(database) == [approved]


async def test_a_changed_email_address_reaches_what_is_not_sent_yet(
    database: Database, settings: Settings, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)
    async with database.unit_of_work() as session:
        await change_address(session, approved.account_id, "new@example.com", confirmed=True)

    assert not await begin(database, claimed)
    await prepare(database, settings, approved, with_model=False)
    assert await records(database) == []
    assert await approve_as_shown(database, approved)
    async with database.unit_of_work() as session:
        loaded = await load_submission(session, await claim(database, approved))
    assert loaded is not None
    assert "new@example.com" in "".join(one.model_dump_json() for one in loaded.settled)


async def test_nothing_is_prepared_again_once_it_was_sent(
    database: Database, approved: WantedJob
) -> None:
    await send(database, approved)
    await state(FullName(name="Someone Else"), database, approved)

    assert await due(database) == []
    assert await try_claim(database, approved) is None


async def test_no_second_copy_of_a_job_is_applied_to(database: Database, ready: Ready) -> None:
    first, second = await ready("Gardener"), await ready("Gardener, evenings")
    for one in (first, second):
        assert await approve_as_shown(database, one)
    claims = [await claim(database, one) for one in (first, second)]
    async with database.unit_of_work() as session:
        await session.execute(update(JobPostingRecord).values(same_job_id=first.posting_id))

    begun = await asyncio.gather(*(begin(database, one) for one in claims))

    assert sorted(begun) == [False, True]


async def test_the_limit_of_a_day_holds_for_each_person(database: Database, ready: Ready) -> None:
    jobs = [await ready(title) for title in ("Gardener", "Florist", "Forester")]
    for one in jobs:
        assert await approve_as_shown(database, one)
    assert len(await to_send(database, limit=2)) == 2
    first, second, third = [await claim(database, one) for one in jobs]

    begun = await asyncio.gather(
        *(begin(database, one, per_day=2) for one in (first, second, third))
    )

    assert sorted(begun) == [False, True, True]
    await end_lease_of_approved(database)
    assert await to_send(database, per_day=2) == []
    assert len(await to_send(database, per_day=3)) == 1
    async with database.unit_of_work() as session:
        await session.execute(
            update(SubmissionRecord)
            .where(SubmissionRecord.begun_at.is_not(None))
            .values(begun_at=func.now() - timedelta(days=1, seconds=1))
        )
    [left] = await to_send(database, per_day=1)
    assert await try_submission(database, left, per_day=1) is not None


async def test_an_attended_application_goes_first_and_past_the_daily_limit(
    database: Database, ready: Ready
) -> None:
    sent, waiting, attended = [await ready(title) for title in ("Gardener", "Florist", "Forester")]
    assert await approve_as_shown(database, sent)
    await send(database, sent)
    assert await approve_as_shown(database, waiting)
    assert await approve_as_shown(database, attended, attended=True)

    assert len(await to_send(database)) == 2
    [first] = await to_send(database, per_day=1)
    claimed = await try_submission(database, first, per_day=1)

    assert claimed is not None
    assert (claimed.posting_id, claimed.attended) == (attended.posting_id, True)
    assert (await to_send(database))[0] != first
    assert await begin(database, claimed, per_day=1)
    assert (await shown(database, attended)).attended


async def test_of_two_that_are_due_the_attended_one_is_first(
    database: Database, ready: Ready
) -> None:
    waiting, attended = [await ready(title) for title in ("Gardener", "Florist")]
    assert await approve_as_shown(database, waiting)
    assert await approve_as_shown(database, attended, attended=True)

    [first] = await to_send(database, limit=1)

    claimed = await try_submission(database, first)
    assert claimed is not None
    assert claimed.posting_id == attended.posting_id


async def test_an_attended_application_waits_while_the_agent_is_paused(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    assert await approve_as_shown(database, wanted, attended=True)
    claimed = await claim(database, wanted)
    await end_lease(database)
    async with database.unit_of_work() as session:
        await set_paused(session, wanted.account_id, paused=True)

    assert await to_send(database) == []
    assert not await begin(database, claimed)


async def test_the_next_approval_says_anew_whether_the_person_attends(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    assert await approve_as_shown(database, wanted, attended=True)
    async with database.unit_of_work() as session:
        await stop_submission(session, await claim(database, wanted), CAPTCHA)

    assert await approve_as_shown(database, wanted)

    assert not (await claim(database, wanted)).attended


async def are_blocked_on_a_lock(database: Database, count: int) -> bool:
    return await count_blocked_on_a_lock(database) == count


async def reopen(database: Database, claimed: SubmissionClaim) -> bool:
    async with database.unit_of_work() as session:
        return await reopen_sending(session, claimed)


async def test_a_refused_application_is_sent_again_under_the_same_claim(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    assert await approve_as_shown(database, wanted, attended=True)
    claimed = await claim(database, wanted)
    assert not await reopen(database, claimed)
    assert await begin(database, claimed)

    assert await reopen(database, claimed)

    assert (await shown(database, wanted)).submission == "approved"
    assert await to_send(database) == []
    assert await try_submission(database, claimed.submission_id) is None
    assert await begin(database, claimed)
    await end(database, claimed, "sent")
    assert (await shown(database, wanted)).submission == "sent"
    assert not await reopen(database, claimed)


async def test_nothing_is_opened_again_once_the_claim_has_run_out(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    assert await approve_as_shown(database, wanted, attended=True)
    claimed = await claim(database, wanted)
    assert await begin(database, claimed)

    late = claimed.model_copy(update={"leased_until": claimed.leased_until - timedelta(days=1)})

    assert not await reopen(database, late)
    assert (await shown(database, wanted)).submission == "sending"


async def test_what_was_sent_outlives_the_application(
    database: Database, approved: WantedJob
) -> None:
    await send(database, approved)
    async with database.unit_of_work() as session:
        await session.execute(delete(ApplicationRecord))
        await session.execute(delete(JobDecisionRecord))

    assert (await only(database)).state == "sent"
    after = await decide_on_job(
        approved.account_id, approved.posting_id, "apply", database=database
    )
    assert after == "applied"


async def test_what_was_sent_goes_with_the_account(database: Database, approved: WantedJob) -> None:
    await send(database, approved)
    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord))

    assert await records(database) == []


async def test_only_what_the_person_saw_is_approved(database: Database, ready: Ready) -> None:
    wanted = await ready("Gardener")
    seen = await read_application(wanted.account_id, wanted.posting_id, database=database)
    await answer_questions(
        wanted,
        AnswersGiven({"email": TextAnswer(text="new@example.com")}, TODAY, seen.profile_version),
        company_limit=COMPANY_LIMIT,
        database=database,
    )

    assert not await approve_application(wanted, seen=seen.version, database=database)
    assert await records(database) == []
    assert await approve_as_shown(database, wanted)


async def test_an_approval_is_withdrawn_until_the_sending_begins(
    database: Database, approved: WantedJob
) -> None:
    claimed = await claim(database, approved)

    assert await withdraw_approval(approved, database=database)
    assert not await begin(database, claimed)
    assert await records(database) == []

    assert await approve_as_shown(database, approved)
    assert await begin(database, await claim(database, approved))
    assert not await withdraw_approval(approved, database=database)
    assert (await only(database)).state == "sending"


async def test_withdrawing_keeps_the_reason_of_a_stop(
    database: Database, approved: WantedJob
) -> None:
    async with database.unit_of_work() as session:
        await stop_submission(session, await claim(database, approved), CAPTCHA)

    assert not await withdraw_approval(approved, database=database)
    assert (await shown(database, approved)).stop == CAPTCHA


async def test_the_person_says_what_became_of_an_unconfirmed_application(
    database: Database, ready: Ready
) -> None:
    jobs = [await ready(title) for title in ("Gardener", "Baker")]
    for wanted, arrived in zip(jobs, (True, False), strict=True):
        assert await approve_as_shown(database, wanted)
        claimed = await claim(database, wanted)
        assert await begin(database, claimed)
        assert not await settle_unconfirmed(wanted, arrived=arrived, database=database)
        await end(database, claimed, "unconfirmed")
        assert await settle_unconfirmed(wanted, arrived=arrived, database=database)
        assert not await settle_unconfirmed(wanted, arrived=not arrived, database=database)
    arrived_one, lost = [await shown(database, wanted) for wanted in jobs]

    assert arrived_one.submission == "sent"
    assert lost.stop == Stop(reason="not_arrived")
    assert not await approve_as_shown(database, jobs[0])
    assert await approve_as_shown(database, jobs[1])
    assert await begin(database, await claim(database, jobs[1]))


async def test_a_job_applied_for_by_hand_is_not_applied_for_again(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")

    assert await record_applied_by_hand(wanted, database=database)
    assert not await record_applied_by_hand(wanted, database=database)
    assert not await approve_as_shown(database, wanted)
    assert await to_send(database) == []
    assert (await shown(database, wanted)).submission == "by_hand"

    assert await forget_applied_by_hand(wanted, database=database)
    assert not await forget_applied_by_hand(wanted, database=database)
    assert await approve_as_shown(database, wanted)
    assert not await record_applied_by_hand(wanted, database=database)


@pytest.mark.parametrize("action", ["skip", "undo"])
async def test_nothing_is_recorded_by_hand_for_a_yes_that_is_just_going(
    database: Database, ready: Ready, action: DecisionAction
) -> None:
    wanted = await ready("Gardener")
    async with database.unit_of_work() as session:
        await act(session, wanted.account_id, wanted.posting_id, action)
        recorded = asyncio.create_task(record_applied_by_hand(wanted, database=database))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(ApplicationNotFoundError):
        await recorded
    assert await records(database) == []


@pytest.mark.parametrize("action", ["skip", "undo"])
async def test_a_preparation_that_begins_waits_for_a_decision_being_made(
    database: Database, ready: Ready, action: DecisionAction
) -> None:
    wanted = await ready("Gardener")
    await state(FullName(name="Someone Else"), database, wanted)
    assert await due(database) == [wanted]
    async with database.unit_of_work() as session:
        await lock_applications(session, ApplicationRecord.account_id == wanted.account_id)
        deciding = asyncio.create_task(
            decide_on_job(wanted.account_id, wanted.posting_id, action, database=database)
        )
        await eventually(lambda: is_blocked_on_a_lock(database))
        claiming = asyncio.create_task(try_claim(database, wanted))
        await eventually(lambda: are_blocked_on_a_lock(database, 2))

    await deciding
    assert await claiming is None


@pytest.mark.parametrize("ending", ["stopped", "opened again", "not arrived"])
async def test_a_sending_ends_only_after_a_decision_being_made(
    database: Database, approved: WantedJob, ending: str
) -> None:
    claimed = await claim(database, approved)
    assert await begin(database, claimed)
    if ending == "not arrived":
        await end(database, claimed, "unconfirmed")

    async def end_it() -> None:
        if ending == "stopped":
            await end(database, claimed, CAPTCHA)
        elif ending == "opened again":
            assert await reopen(database, claimed)
        else:
            assert await settle_unconfirmed(approved, arrived=False, database=database)

    async with database.unit_of_work() as session:
        await lock_applications(session, ApplicationRecord.account_id == approved.account_id)
        ended = asyncio.create_task(end_it())
        await eventually(lambda: is_blocked_on_a_lock(database))
        assert await act(session, approved.account_id, approved.posting_id, "skip") == "applied"
    await ended

    after = "approved" if ending == "opened again" else "stopped"
    assert (await shown(database, approved)).submission == after


async def test_an_application_by_hand_takes_nothing_from_the_daily_limit(
    database: Database, ready: Ready
) -> None:
    by_hand, wanted = [await ready(title) for title in ("Gardener", "Baker")]
    assert await record_applied_by_hand(by_hand, database=database)
    assert await approve_as_shown(database, wanted)

    assert len(await to_send(database, per_day=1)) == 1


async def test_nobody_records_an_application_for_another_person(
    database: Database, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    stranger = await add_account(database, "stranger@example.com")

    with pytest.raises(ApplicationNotFoundError):
        await record_applied_by_hand(
            WantedJob(account_id=stranger, posting_id=wanted.posting_id), database=database
        )
    assert await records(database) == []
