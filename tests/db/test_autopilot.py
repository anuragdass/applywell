import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db import autopilot
from applywell.db.agent_state import set_paused
from applywell.db.applications import finish_preparation, prepare_anew
from applywell.db.autopilot import (
    accounts_on_autopilot,
    approve_for_the_person,
    count_sent_with_approval,
    read_autopilot,
    read_offers,
    room_for_jobs,
    turn_off,
    turn_on,
)
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.db.job_decisions import choose_for_the_person
from applywell.db.models import (
    ApplicationRecord,
    AutopilotRecord,
    JobDecisionRecord,
    JobPostingRecord,
    SubmissionRecord,
)
from applywell.db.restored_data import secure_restored_data
from applywell.db.submission_guard import withdraw_unsent
from applywell.db.submissions import approve, begin_sending, hold_back, stop_submission
from applywell.graphs import application
from applywell.schemas.applications import (
    ApplicationClaim,
    ApplicationState,
    SettledQuestion,
    WantedJob,
)
from applywell.schemas.autopilot import Autopilot, AutopilotRules
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.profile import FullName
from applywell.services.applications import (
    forget_applied_by_hand,
    record_applied_by_hand,
    withdraw_approval,
)
from applywell.services.job_decisions import decide_on_job
from tests.conftest import add_account, delete_account, eventually, is_blocked_on_a_lock
from tests.db.test_submissions import (
    CAPTCHA,
    PER_DAY,
    SENT,
    Ready,
    approve_as_shown,
    begin,
    claim,
    end,
    only,
    ready,
    records,
    send,
    shown,
    to_send,
)
from tests.graphs.test_application import (
    AUSTIN,
    EMAIL,
    HOME,
    LIVES,
    NEAR,
    ai,
    ask_in_form,
    board_id,
    due,
    end_wait,
    job,
    prepare,
    state,
    suggested_words,
    try_claim,
)
from tests.services.application_answers.asking import asked
from tests.services.application_answers.test_by_model import drafted, reviewed, text
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_applications import COMPANY_LIMIT, answer
from tests.services.test_open_jobs import Job, add_board, add_job, decide

__all__ = ["ai", "board_id", "job", "ready"]

RULES = AutopilotRules(per_day=5, may_miss=0)


async def switch_on(database: Database, account_id: UUID, rules: AutopilotRules = RULES) -> None:
    async with database.unit_of_work() as session:
        await turn_on(session, account_id, rules)


async def switch_off(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await turn_off(session, account_id)


async def room(database: Database, account_id: UUID) -> int:
    async with database.unit_of_work() as session:
        return await room_for_jobs(session, account_id)


async def choose_job(database: Database, account_id: UUID, posting_id: UUID) -> bool:
    async with database.unit_of_work() as session:
        return await choose_for_the_person(session, account_id, posting_id)


async def approvals(database: Database) -> list[bool]:
    """Whether each approval is one of autopilot."""
    return [one.by_agent for one in await records(database) if one.state == "approved"]


async def is_held_back(database: Database) -> bool:
    async with database.unit_of_work() as session:
        return (await session.scalars(select(ApplicationRecord.held_back))).one()


@pytest.fixture
async def on_autopilot(database: Database, account_id: UUID) -> UUID:
    await switch_on(database, account_id)
    return account_id


async def test_it_is_off_until_it_is_turned_on_and_remembers_the_rules(
    database: Database, account_id: UUID
) -> None:
    async def now() -> Autopilot | None:
        async with database.unit_of_work() as session:
            return await read_autopilot(session, account_id)

    assert await now() is None
    await switch_on(database, account_id)
    assert await now() == Autopilot(turned_on=True, per_day=5, may_miss=0)
    await switch_on(database, account_id, AutopilotRules(per_day=2, may_miss=1))
    await switch_off(database, account_id)
    assert await now() == Autopilot(turned_on=False, per_day=2, may_miss=1)


async def test_what_becomes_ready_is_approved_only_while_it_is_on(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    before = await ready("Gardener")
    await switch_on(database, account_id)
    during = await ready("Florist")
    await switch_off(database, account_id)
    after = await ready("Baker")

    assert await records(database) == []
    assert [(await shown(database, one)).submission for one in (before, during, after)] == [
        None
    ] * 3


async def test_an_approval_of_autopilot_is_sent_like_any_other(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")

    assert await approvals(database) == [True]
    assert (await shown(database, wanted)).approved_by_agent
    await send(database, wanted)
    assert (await only(database)).state == "sent"


async def test_only_those_the_person_approved_count_towards_autopilot(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    by_the_person, by_hand = await ready("Gardener"), await ready("Florist")
    assert await approve_as_shown(database, by_the_person)
    await send(database, by_the_person)
    assert await record_applied_by_hand(by_hand, database=database)
    await add_sent_by_autopilot(database, await ready("Baker"))

    async with database.unit_of_work() as session:
        assert await count_sent_with_approval(session, account_id) == 1


async def add_sent_by_autopilot(database: Database, wanted: WantedJob) -> None:
    async with database.unit_of_work() as session:
        session.add(
            SubmissionRecord(
                account_id=wanted.account_id,
                posting_id=wanted.posting_id,
                state="sent",
                by_agent=True,
                begun_at=func.now(),
                sent={},
            )
        )


async def test_what_waited_before_it_was_turned_on_goes_on_waiting(
    database: Database, ai: Settings, ready: Ready, account_id: UUID
) -> None:
    wanted = await ready("Gardener")
    await switch_on(database, account_id)
    await state(FullName(name="Someone Else"), database, wanted)
    await prepare(database, ai, wanted)

    assert await approvals(database) == []
    assert (await shown(database, wanted)).state == "ready"


async def test_new_rules_do_not_hold_back_what_it_would_approve(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    await switch_on(database, on_autopilot, AutopilotRules(per_day=1, may_miss=2))
    await state(FullName(name="Someone Else"), database, wanted)
    await prepare(database, ai, wanted)

    assert await approvals(database) == [True]


@pytest.mark.usefixtures("on_autopilot")
@pytest.mark.parametrize(("label", "waits"), [("What drives you?", True), ("Pronouns", False)])
async def test_an_answer_waits_for_a_look_when_the_profile_may_have_overtaken_it(
    database: Database, ai: Settings, job: WantedJob, *, label: str, waits: bool
) -> None:
    await ask_in_form(database, job.posting_id, asked(label, field="question_asked"))
    await prepare(database, ai, job, with_model=False)
    await answer(database, job, question_asked="Growing things")
    assert await approvals(database) == [True]

    await state(FullName(name="Someone Else"), database, job)
    await prepare(database, ai, job, with_model=False)

    assert await is_held_back(database) is waits
    assert await approvals(database) == ([] if waits else [True])


async def test_an_application_the_person_takes_back_is_never_approved_for_them(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    assert await withdraw_approval(wanted, database=database)
    await state(FullName(name="Someone Else"), database, wanted)
    await prepare(database, ai, wanted)

    assert await approvals(database) == []
    assert await approve_as_shown(database, wanted)
    assert await approvals(database) == [False]
    assert not await is_held_back(database)


async def test_what_the_person_had_approved_waits_for_them_again(
    database: Database, ai: Settings, ready: Ready, account_id: UUID
) -> None:
    wanted = await ready("Gardener")
    await switch_on(database, account_id)
    assert await approve_as_shown(database, wanted)
    await state(FullName(name="Someone Else"), database, wanted)
    await prepare(database, ai, wanted)

    assert await approvals(database) == []
    assert (await shown(database, wanted)).approval_ended
    assert await approve_as_shown(database, wanted)
    assert await approvals(database) == [False]


@pytest.mark.parametrize("by_agent", [False, True])
@pytest.mark.parametrize("attended", [False, True])
async def test_an_answer_changed_during_the_preparation_waits_for_the_person(
    database: Database,
    ai: Settings,
    ready: Ready,
    *,
    attended: bool,
    by_agent: bool,
) -> None:
    wanted = await ready("Gardener")
    await switch_on(database, wanted.account_id)
    async with database.unit_of_work() as session:
        assert await approve(session, wanted, attended=attended, by_agent=by_agent)
        await prepare_anew(session, wanted.posting_id, ())
    await answer(database, wanted, email="new@example.com")
    await prepare(database, ai, wanted)

    assert await approvals(database) == []
    assert (await shown(database, wanted)).state == "ready"
    assert await is_held_back(database)


@pytest.mark.parametrize("attended", [False, True])
async def test_what_could_not_be_sent_or_is_being_finished_waits_for_the_person(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready, attended: bool
) -> None:
    wanted = await ready("Gardener")
    claimed = await claim(database, wanted)
    assert await begin(database, claimed)
    await end(database, claimed, CAPTCHA)
    if attended:
        assert await approve_as_shown(database, wanted, attended=True)
    await state(FullName(name="Someone Else"), database, wanted)
    await prepare(database, ai, wanted)

    assert await records(database) == []
    assert (await shown(database, wanted)).state == "ready"


@pytest.mark.parametrize("stopped", [False, True])
async def test_what_was_not_applied_for_by_hand_after_all_waits_for_the_person(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready, stopped: bool
) -> None:
    wanted = await ready("Gardener")
    if stopped:
        claimed = await claim(database, wanted)
        assert await begin(database, claimed)
        await end(database, claimed, CAPTCHA)
        await prepare_for_a_changed_form(database, wanted)
    else:
        assert await withdraw_approval(wanted, database=database)
    assert await record_applied_by_hand(wanted, database=database)
    assert await forget_applied_by_hand(wanted, database=database)
    await prepare_for_a_changed_form(database, wanted)
    await prepare(database, ai, wanted)

    assert await approvals(database) == []
    assert (await shown(database, wanted)).state == "ready"


async def prepare_for_a_changed_form(database: Database, wanted: WantedJob) -> None:
    async with database.unit_of_work() as session:
        await prepare_anew(session, wanted.posting_id, ())


@pytest.mark.parametrize("the_form_changes", [False, True])
async def test_what_the_limit_of_a_company_left_to_the_person_stays_with_them(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready, the_form_changes: bool
) -> None:
    first, _, third = [await ready(title) for title in ("Gardener", "Florist", "Baker")]
    await decide(database, on_autopilot, first.posting_id, "skip")
    if the_form_changes:
        await prepare_for_a_changed_form(database, third)
    else:
        await state(FullName(name="Someone Else"), database, third)
    told = await shown(database, third)
    await prepare(database, ai, third)

    assert told.held_back
    assert (await shown(database, third)).submission is None


async def test_what_was_ready_while_it_was_off_waits_also_when_it_is_turned_on_meanwhile(
    database: Database, ai: Settings, ready: Ready, account_id: UUID
) -> None:
    wanted = await ready("Gardener")
    await prepare_for_a_changed_form(database, wanted)
    await switch_on(database, account_id)
    await prepare(database, ai, wanted)

    assert await approvals(database) == []


async def test_what_becomes_ready_while_the_profile_changes_is_decided_after_the_next_look(
    database: Database, ai: Settings, on_autopilot: UUID, job: WantedJob, use_model: UseModel
) -> None:
    use_model()
    await ask_in_form(database, job.posting_id, EMAIL, HOME)
    await prepare(database, ai, job, with_model=False)
    await state(FullName(name="Someone Else"), database, job)
    await answer(database, job, question_home="Austin")
    between = await shown(database, job)
    await prepare(database, ai, job, with_model=False)

    assert (between.state, between.held_back) == ("preparing", False)
    assert await approvals(database) == [True]


async def test_an_answer_for_all_jobs_does_not_keep_the_next_application_waiting(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready, use_model: UseModel
) -> None:
    both = [await ready("Gardener"), await ready("Florist")]
    for wanted in both:
        await ask_in_form(database, wanted.posting_id, EMAIL, HOME)
        await prepare_for_a_changed_form(database, wanted)
        await prepare(database, ai, wanted, with_model=False)
    assert await approvals(database) == []

    await answer(database, both[0], keep=True, question_home="Austin")
    await answer(database, both[1], question_home="Austin")
    for wanted in await due(database):
        await prepare(database, ai, wanted, with_model=False)

    assert await approvals(database) == [True, True]


async def test_a_profile_that_changes_during_the_first_preparation_keeps_nothing_waiting(
    database: Database,
    ai: Settings,
    on_autopilot: UUID,
    job: WantedJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL)
    during_the_next_preparation(monkeypatch, lambda: change_the_name(database, job))
    await prepare(database, ai, job, with_model=False)
    assert await approvals(database) == []
    await prepare(database, ai, job, with_model=False)

    assert await approvals(database) == [True]


async def change_the_name(database: Database, job: WantedJob) -> None:
    await state(FullName(name="Someone Else"), database, job)


def during_the_next_preparation(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[None]]
) -> None:
    """Just before it writes what it found."""

    async def meanwhile(
        session: AsyncSession,
        claimed: ApplicationClaim,
        basis_key: str,
        settled: Sequence[SettledQuestion],
        became: ApplicationState,
    ) -> bool | None:
        monkeypatch.undo()
        await change()
        return await finish_preparation(session, claimed, basis_key, settled, became)

    monkeypatch.setattr(application, "finish_preparation", meanwhile)


@pytest.mark.usefixtures("on_autopilot")
@pytest.mark.parametrize("overtaken_by", ["an answer", "a changed form", "a newer preparation"])
async def test_a_preparation_that_was_overtaken_decides_nothing(
    database: Database,
    ai: Settings,
    job: WantedJob,
    *,
    monkeypatch: pytest.MonkeyPatch,
    overtaken_by: str,
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL)

    async def overtake() -> None:
        match overtaken_by:
            case "an answer":
                await answer(database, job, email="new@example.com")
            case "a changed form":
                await prepare_for_a_changed_form(database, job)
            case _:
                await end_wait(database)
                await try_claim(database, job)

    during_the_next_preparation(monkeypatch, overtake)
    await prepare(database, ai, job, with_model=False)
    between = await shown(database, job)
    await end_wait(database)
    await prepare(database, ai, job, with_model=False)

    assert (between.state, between.held_back) == ("preparing", False)
    assert await approvals(database) == [True]


async def test_a_preparation_that_ends_after_a_newer_one_changes_nothing(
    database: Database,
    ai: Settings,
    on_autopilot: UUID,
    job: WantedJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL)

    async def prepare_meanwhile() -> None:
        await end_wait(database)
        await prepare(database, ai, job, with_model=False)
        await change_the_name(database, job)

    during_the_next_preparation(monkeypatch, prepare_meanwhile)
    await prepare(database, ai, job, with_model=False)
    assert not await is_held_back(database)
    await prepare(database, ai, job, with_model=False)

    assert await approvals(database) == [True]


async def test_a_preparation_that_ends_after_a_newer_one_leaves_its_approval_alone(
    database: Database,
    ai: Settings,
    on_autopilot: UUID,
    job: WantedJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL)
    of_the_newer: list[SubmissionRecord] = []

    async def prepare_meanwhile() -> None:
        await end_wait(database)
        await prepare(database, ai, job, with_model=False)
        of_the_newer.append(await only(database))

    during_the_next_preparation(monkeypatch, prepare_meanwhile)
    await prepare(database, ai, job, with_model=False)

    assert (await only(database)).id == of_the_newer[0].id
    assert not await is_held_back(database)


async def test_a_profile_that_changes_during_the_decision_leads_to_another_look(
    database: Database,
    ai: Settings,
    on_autopilot: UUID,
    job: WantedJob,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL)

    async def changed_since(session: AsyncSession, wanted: WantedJob, *, by_agent: bool) -> bool:
        monkeypatch.undo()
        await change_the_name(database, job)
        return await approve(session, wanted, by_agent=by_agent)

    monkeypatch.setattr(autopilot, "approve", changed_since)
    await prepare(database, ai, job, with_model=False)
    between = await shown(database, job)
    await prepare(database, ai, job, with_model=False)

    assert (between.state, between.held_back) == ("preparing", False)
    assert await approvals(database) == [True]


@pytest.mark.parametrize(
    ("by_agent", "preparing"), [(False, False), (False, True), (True, False), (True, True)]
)
@pytest.mark.parametrize("ended_by", ["another yes", "a restored backup"])
async def test_an_approval_that_ends_leaves_the_application_to_the_person(
    database: Database,
    ready: Ready,
    *,
    by_agent: bool,
    preparing: bool,
    ended_by: str,
) -> None:
    wanted = await ready("Gardener")
    async with database.unit_of_work() as session:
        assert await approve(session, wanted, by_agent=False)
        await session.execute(update(SubmissionRecord).values(by_agent=by_agent))
    if preparing:
        await prepare_for_a_changed_form(database, wanted)
    match ended_by:
        case "another yes":
            await decide(database, wanted.account_id, wanted.posting_id, "apply")
        case _:
            async with database.unit_of_work() as session:
                await secure_restored_data(session)
    async with database.unit_of_work() as session:
        await turn_on(session, wanted.account_id, RULES)
        outcome = await approve_for_the_person(session, wanted, COMPANY_LIMIT)

    assert (await shown(database, wanted)).held_back
    assert outcome == "still_waits"
    assert await approvals(database) == []


@pytest.mark.parametrize("preparing", [False, True])
async def test_what_it_had_approved_waits_for_the_person_once_it_was_turned_off(
    database: Database, ai: Settings, on_autopilot: UUID, ready: Ready, preparing: bool
) -> None:
    wanted = await ready("Gardener")
    if preparing:
        await prepare_for_a_changed_form(database, wanted)
    await switch_off(database, on_autopilot)
    await switch_on(database, on_autopilot)
    if not preparing:
        await prepare_for_a_changed_form(database, wanted)
    await prepare(database, ai, wanted)

    assert await is_held_back(database)
    assert await approvals(database) == []


@pytest.mark.parametrize("again_after", ["the update", "a changed form", "a restored backup"])
@pytest.mark.parametrize("turned_on_before", [False, True])
async def test_what_an_earlier_version_left_to_the_person_goes_on_waiting(
    database: Database, ai: Settings, ready: Ready, again_after: str, *, turned_on_before: bool
) -> None:
    wanted = await ready("Gardener")
    if turned_on_before:
        await switch_on(database, wanted.account_id)
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationRecord).values(held_back=False, basis_key="of an earlier version")
        )
        if again_after == "a restored backup":
            await secure_restored_data(session)
            await set_paused(session, wanted.account_id, paused=False)
    if again_after == "a changed form":
        await prepare_for_a_changed_form(database, wanted)
    told = await shown(database, wanted)
    await switch_on(database, wanted.account_id)
    await prepare(database, ai, wanted)

    assert told.held_back
    assert await is_held_back(database)
    assert await approvals(database) == []


async def test_the_last_answer_lets_it_go_out_and_a_changed_one_holds_it_back(
    database: Database, ai: Settings, on_autopilot: UUID, job: WantedJob, use_model: UseModel
) -> None:
    use_model()
    await ask_in_form(database, job.posting_id, EMAIL, HOME)
    await prepare(database, ai, job, with_model=False)
    assert await approvals(database) == []

    await answer(database, job, question_home="Austin")
    answered = await approvals(database)
    await answer(database, job, question_home="Dallas")

    assert answered == [True]
    assert await approvals(database) == []
    assert await is_held_back(database)


async def test_a_suggestion_keeps_an_application_waiting(
    database: Database, ai: Settings, on_autopilot: UUID, job: WantedJob, use_model: UseModel
) -> None:
    await ask_in_form(database, job.posting_id, EMAIL, NEAR)
    await state(AUSTIN, database, job)
    use_model(drafted(text("Austin", LIVES)), reviewed(True))

    await prepare(database, ai, job)

    assert await suggested_words(database) == "Austin"
    assert await approvals(database) == []


async def test_a_company_gets_no_more_than_its_share(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    for title in ("Gardener", "Florist", "Baker"):
        await ready(title)

    assert await approvals(database) == [True, True]


@pytest.mark.parametrize(("days_ago", "approved"), [(29, False), (31, True)])
async def test_what_was_sent_long_ago_no_longer_counts_for_a_company(
    database: Database, on_autopilot: UUID, ready: Ready, days_ago: int, approved: bool
) -> None:
    for title in ("Gardener", "Florist"):
        await send(database, await ready(title))
    long_ago = func.now() - timedelta(days=days_ago)
    async with database.unit_of_work() as session:
        await session.execute(update(SubmissionRecord).values(begun_at=long_ago, ended_at=long_ago))
    await ready("Baker")

    assert await approvals(database) == [True] * approved


async def test_nobody_elses_autopilot_approves(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    await switch_on(database, await add_account(database, "stranger@example.com"))
    await ready("Gardener")

    assert await records(database) == []


async def test_turning_it_off_withdraws_only_what_it_approved_itself(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    by_the_person = await ready("Gardener")
    assert await approve_as_shown(database, by_the_person)
    await switch_on(database, account_id)
    await ready("Florist")

    await switch_off(database, account_id)

    assert [one.posting_id for one in await records(database)] == [by_the_person.posting_id]


async def test_a_sending_that_has_begun_outlives_the_switch(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    claimed = await claim(database, await ready("Gardener"))
    assert await begin(database, claimed)

    await switch_off(database, on_autopilot)

    await end(database, claimed, "sent")
    assert (await only(database)).state == "sent"


async def test_an_approval_that_is_just_being_made_is_withdrawn_too(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    wanted = await ready("Gardener")
    await switch_on(database, account_id)
    async with database.unit_of_work() as session:
        await session.execute(update(ApplicationRecord).values(held_back=False))

    async with approving(database, wanted) as switching:
        turned_off = asyncio.create_task(switch_off(database, account_id))
        await switching(turned_off)

    assert await records(database) == []


async def test_turning_it_off_waits_for_a_preparation_that_is_just_ending(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    async with database.unit_of_work() as session:
        await hold_back(session, wanted, held=False)
        await withdraw_unsent(session, on_autopilot, [wanted.posting_id])
        turned_off = asyncio.create_task(switch_off(database, on_autopilot))
        await eventually(lambda: is_blocked_on_a_lock(database))
        assert await approve_for_the_person(session, wanted, COMPANY_LIMIT) == "approved"
    await turned_off

    assert await records(database) == []
    assert await is_held_back(database)


async def test_having_applied_oneself_waits_for_a_preparation_that_is_just_ending(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    async with database.unit_of_work() as session:
        await withdraw_unsent(session, on_autopilot, [wanted.posting_id])
    async with database.unit_of_work() as session:
        await hold_back(session, wanted, held=False)
        await publish_event(session, on_autopilot, ApplicationsChanged())
        recorded = asyncio.create_task(record_applied_by_hand(wanted, database=database))
        await eventually(lambda: is_blocked_on_a_lock(database))
        assert await approve_for_the_person(session, wanted, COMPANY_LIMIT) == "approved"

    assert not await recorded
    assert await approvals(database) == [True]


@pytest.mark.usefixtures("on_autopilot")
@pytest.mark.parametrize(
    "meanwhile", ["a preparation begins", "a preparation ends", "the form changes"]
)
async def test_one_that_is_just_being_stopped_waits_for_the_person(
    database: Database,
    ai: Settings,
    ready: Ready,
    *,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
) -> None:
    wanted = await ready("Gardener")
    claimed = await claim(database, wanted)
    await change_the_name(database, wanted)
    stops: list[asyncio.Task[None]] = []

    async def begin_to_stop() -> None:
        about_to_end = asyncio.Event()

        async def stop() -> None:
            async with database.unit_of_work() as session:
                assert await stop_submission(session, claimed, CAPTCHA)
                about_to_end.set()
                await eventually(lambda: is_blocked_on_a_lock(database))

        stops.append(asyncio.create_task(stop()))
        await about_to_end.wait()

    if meanwhile == "a preparation ends":
        during_the_next_preparation(monkeypatch, begin_to_stop)
    else:
        await begin_to_stop()
    if meanwhile == "the form changes":
        await prepare_for_a_changed_form(database, wanted)
    await prepare(database, ai, wanted, with_model=False)
    await asyncio.gather(*stops)

    assert len(stops) == 1
    assert await is_held_back(database)
    assert await approvals(database) == []


async def test_a_form_that_changes_leaves_a_sending_alone_that_is_just_beginning(
    database: Database, on_autopilot: UUID, ready: Ready
) -> None:
    wanted = await ready("Gardener")
    claimed = await claim(database, wanted)
    async with database.unit_of_work() as session:
        assert await begin_sending(session, claimed, SENT, per_day=PER_DAY)
        changed = asyncio.create_task(prepare_for_a_changed_form(database, wanted))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await changed

    now = await shown(database, wanted)
    assert (now.state, now.submission) == ("ready", "sending")


@asynccontextmanager
async def approving(
    database: Database, wanted: WantedJob
) -> AsyncGenerator[Callable[[asyncio.Task[None]], Awaitable[None]]]:
    waiting: list[asyncio.Task[None]] = []

    async def meanwhile(task: asyncio.Task[None]) -> None:
        waiting.append(task)
        await eventually(lambda: is_blocked_on_a_lock(database))

    async with database.unit_of_work() as session:
        assert await approve_for_the_person(session, wanted, COMPANY_LIMIT) == "approved"
        yield meanwhile
    await asyncio.gather(*waiting)


async def test_nothing_it_approved_is_sent_beyond_the_number_the_person_chose(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    await switch_on(database, account_id, AutopilotRules(per_day=1, may_miss=0))
    first, second = await ready("Gardener"), await ready("Florist")
    claimed = await claim(database, second)
    await send(database, first)

    assert await to_send(database) == []
    assert not await begin(database, claimed)
    await switch_on(database, account_id, AutopilotRules(per_day=2, may_miss=0))
    assert await begin(database, claimed)


async def test_the_number_of_autopilot_does_not_bind_the_person(
    database: Database, ready: Ready, account_id: UUID
) -> None:
    own = await ready("Gardener")
    await switch_on(database, account_id, AutopilotRules(per_day=1, may_miss=0))
    await send(database, await ready("Florist"))

    assert await approve_as_shown(database, own)
    assert len(await to_send(database)) == 1


async def test_a_job_it_chose_says_so_and_one_the_person_decided_on_is_left_alone(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    fresh, skipped = [await add_job(database, board_id, one) for one in ("Gardener", "Florist")]
    await decide(database, on_autopilot, skipped, "skip")

    assert await choose_job(database, on_autopilot, fresh)
    assert not await choose_job(database, on_autopilot, fresh)
    assert not await choose_job(database, on_autopilot, skipped)

    async with database.unit_of_work() as session:
        found = await session.execute(
            select(
                JobDecisionRecord.posting_id,
                JobDecisionRecord.decision,
                JobDecisionRecord.by_agent,
            )
        )
        decisions = {posting_id: (said, by) for posting_id, said, by in found}
    assert decisions == {fresh: ("apply", True), skipped: ("skip", False)}


async def test_a_choice_for_another_place_of_the_job_is_left_alone(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    here = await add_job(database, board_id, "Gardener")
    async with database.unit_of_work() as session:
        same_job = (await session.scalars(select(JobPostingRecord.same_job_id))).one()
    there = await add_job(database, board_id, "Gardener", Job(same_job=same_job))
    await decide(database, on_autopilot, here, "apply")

    assert not await choose_job(database, on_autopilot, there)


async def test_a_closed_job_is_not_chosen(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    closed = await add_job(database, board_id, "Gardener", Job(closed=True))

    assert not await choose_job(database, on_autopilot, closed)


async def test_a_job_it_chose_that_the_person_undoes_is_skipped(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    assert await choose_job(database, on_autopilot, posting_id)

    first = await decide_on_job(on_autopilot, posting_id, "undo", database=database)
    chosen_again = await choose_job(database, on_autopilot, posting_id)
    second = await decide_on_job(on_autopilot, posting_id, "undo", database=database)

    assert (first, chosen_again, second) == ("skipped", False, "undecided")


async def test_there_is_room_for_a_days_worth_less_what_is_unfinished(
    database: Database, account_id: UUID, board_id: UUID
) -> None:
    assert await room(database, account_id) == 0
    await switch_on(database, account_id, AutopilotRules(per_day=2, may_miss=0))
    assert await room(database, account_id) == 2
    await decide(database, account_id, await add_job(database, board_id, "Own choice"), "apply")
    assert await room(database, account_id) == 2

    posting_id = await add_job(database, board_id, "Gardener")
    assert await choose_job(database, account_id, posting_id)
    assert await room(database, account_id) == 1

    await age_choices(database)
    unfinished = await room(database, account_id)
    await finish(database, account_id, posting_id)
    assert (unfinished, await room(database, account_id)) == (1, 2)

    async with database.unit_of_work() as session:
        await set_paused(session, account_id, paused=True)
    assert await room(database, account_id) == 0


async def test_what_was_chosen_and_finished_today_still_takes_room(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    assert await choose_job(database, on_autopilot, posting_id)
    await finish(database, on_autopilot, posting_id)

    assert await room(database, on_autopilot) == RULES.per_day - 1


async def test_an_application_that_cannot_continue_takes_no_room(
    database: Database, on_autopilot: UUID, board_id: UUID
) -> None:
    posting_id = await add_job(database, board_id, "Gardener")
    assert await choose_job(database, on_autopilot, posting_id)
    await age_choices(database)
    async with database.unit_of_work() as session:
        session.add(
            ApplicationRecord(
                account_id=on_autopilot, posting_id=posting_id, state="cannot_continue"
            )
        )

    assert await room(database, on_autopilot) == RULES.per_day


async def age_choices(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(JobDecisionRecord).values(decided_at=func.now() - timedelta(days=2))
        )


async def finish(database: Database, account_id: UUID, posting_id: UUID) -> None:
    async with database.unit_of_work() as session:
        session.add(
            SubmissionRecord(
                account_id=account_id, posting_id=posting_id, state="by_hand", ended_at=func.now()
            )
        )


async def test_an_offer_counts_what_the_company_has_got_and_will_get(
    database: Database, account_id: UUID, board_id: UUID
) -> None:
    other_board = await add_board(database, "example-orchard-2", "Example Orchard, Inc.")
    far_board = await add_board(database, "far-farm", "Far Farm")
    applied = await add_job(database, board_id, "Gardener")
    offered = await add_job(database, other_board, "Florist")
    elsewhere = await add_job(database, far_board, "Baker")
    ids = [offered, elsewhere]

    async def left() -> list[int]:
        async with database.unit_of_work() as session:
            offers = await read_offers(session, account_id, ids, COMPANY_LIMIT)
        return [offers[one].room for one in ids]

    none_yet = await left()
    await decide(database, account_id, applied, "apply")
    chosen = await left()
    await finish(database, account_id, applied)
    done = await left()

    assert (none_yet, chosen, done) == ([2, 2], [1, 2], [1, 2])


async def test_accounts_that_have_it_on_and_are_not_paused_are_found(
    database: Database, account_id: UUID
) -> None:
    async def found() -> set[UUID]:
        async with database.unit_of_work() as session:
            return set(await accounts_on_autopilot(session, 10))

    paused, off = [await add_account(database, f"{name}@example.com") for name in ("paused", "off")]
    for one in (account_id, paused, off):
        await switch_on(database, one)
    await switch_off(database, off)
    async with database.unit_of_work() as session:
        await set_paused(session, paused, paused=True)

    assert await found() == {account_id}


async def test_deleting_the_account_deletes_its_choices(
    database: Database, on_autopilot: UUID
) -> None:
    await delete_account(database, on_autopilot)

    async with database.unit_of_work() as session:
        assert (await session.scalars(select(AutopilotRecord))).all() == []
