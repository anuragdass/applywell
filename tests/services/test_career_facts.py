import asyncio
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from typing import get_args
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import profile_facts, resumes
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, ProfileFactRecord, ResumeRecord
from applywell.db.profile_facts import (
    FactNotFoundError,
    ShownFactsChangedError,
    UnreadableFactError,
)
from applywell.schemas.career import (
    CAREER_KINDS,
    Achievement,
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.career_facts import CareerFacts, UnusedText
from applywell.schemas.profile import Fact, Phone, ProposedFact
from applywell.schemas.resume_facts import Doubt, DroppedFact, DropReason, FactPart, UnusedLines
from applywell.schemas.stored_resumes import ReadingFailure, ResumeState
from applywell.services.career_facts import (
    CONFIRMED_AT_ONCE_MAX,
    TooManyFactsError,
    confirm_certain_facts,
    count_facts,
    read_career_facts,
)
from applywell.services.profile import (
    RepeatedFactError,
    confirm_fact,
    read_confirmed_facts,
    remove_fact,
    save_user_fact,
)
from applywell.services.resume_proposals import resume_proposals
from tests.account_steps import wait_for
from tests.conftest import (
    add_account,
    count_blocked_on_a_lock,
    delete_account,
    eventually,
    is_blocked_on_a_lock,
)
from tests.db.test_resume_facts import claim, finish, read, remove, upload
from tests.proposed_facts import propose_facts
from tests.services.checked_resumes import (
    checked,
    employment,
    link,
    named,
    position,
    skill,
    study,
)

RESUME = checked(
    experience=(
        employment(
            "Orchard Works",
            position("Head Gardener", start=2020),
            position(doubts=(Doubt.LINES_SHARED,)),
        ),
    ),
    education=(study(degree="B.Sc"),),
    skills=(skill("Pruning"), skill("Grafting"), skill("Skills", Doubt.MAY_BE_A_LABEL)),
    certifications=(named("First Aid"),),
    languages=(named("Marathi"),),
    achievements=(skill("Best Gardener 2021"),),
    links=(link("example.com/Asha"),),
    dropped=tuple(
        DroppedFact(part=part, reason=DropReason.VALUE_NOT_ON_LINES)
        for part in (FactPart.SKILL, FactPart.DATES, FactPart.SKILL)
    ),
)
NEWER_RESUME = checked(
    skills=(skill("Budding"),),
    dropped=(DroppedFact(part=FactPart.LANGUAGE, reason=DropReason.VALUE_NOT_ON_LINES),),
)
NAMED_VALUES: tuple[tuple[CareerValue, CareerValue], ...] = (
    (Skill(name="Grafting"), Skill(name="GRAFTING")),
    (Certification(name="First Aid"), Certification(name="first  aid")),
    (Language(name="Marathi"), Language(name="marathi")),
    (Achievement(name="Best Gardener 2021"), Achievement(name="Best  gardener 2021")),
    (
        Link(link_kind="other", url="https://example.com/Asha"),
        Link(link_kind="portfolio", url="www.Example.com/Asha/"),
    ),
)


def every_fact(view: CareerFacts) -> tuple[Fact, ...]:
    return (
        *view.jobs,
        *view.education,
        *view.skills,
        *view.certifications,
        *view.languages,
        *view.achievements,
        *view.links,
    )


def values(facts: Iterable[Fact]) -> list[object]:
    return [fact.value for fact in facts]


def ids(facts: Iterable[Fact]) -> list[UUID]:
    return [fact.id for fact in facts]


async def view_of(database: Database, account_id: UUID) -> CareerFacts:
    return await read_career_facts(account_id, database=database)


async def found(database: Database, account_id: UUID, value: CareerValue) -> Fact:
    view = await view_of(database, account_id)
    return next(fact for fact in every_fact(view) if fact.value == value)


async def confirm_at_once(database: Database, account_id: UUID, fact_ids: Iterable[UUID]) -> int:
    return await confirm_certain_facts(account_id, tuple(fact_ids), database=database)


def test_the_career_kinds_are_those_of_the_career_values() -> None:
    of_the_values = tuple(
        model.model_fields["kind"].default for model in get_args(CareerValue.__value__)
    )

    assert of_the_values == CAREER_KINDS


async def test_a_person_checks_what_was_read(database: Database, account_id: UUID) -> None:
    await read(database, account_id, RESUME)

    view = await view_of(database, account_id)

    assert values(view.jobs) == [
        Job(employer="Orchard Works", title="Head Gardener", start={"year": 2020, "month": None}),
        Job(employer="Orchard Works", title="Gardener"),
    ]
    assert [fact.value.kind for fact in view.education] == ["education"]
    assert values(view.skills) == [
        Skill(name="Pruning"),
        Skill(name="Grafting"),
        Skill(name="Skills"),
    ]
    assert values(view.certifications) == [Certification(name="First Aid")]
    assert values(view.languages) == [Language(name="Marathi")]
    assert values(view.achievements) == [Achievement(name="Best Gardener 2021")]
    assert values(view.links) == [Link(link_kind="other", url="https://example.com/Asha")]
    assert view.skills[2].doubts == (Doubt.MAY_BE_A_LABEL,)
    assert view.skills[0].evidence == "Skills: Pruning"
    assert view.resume is not None
    assert view.resume.state is ResumeState.READ
    assert list(view.unkept.items()) == [(FactPart.DATES, 1), (FactPart.SKILL, 2)]
    assert (view.waiting_count, len(view.certain_ids)) == (10, 8)
    assert await read_confirmed_facts(account_id, database=database) == ()

    assert await confirm_at_once(database, account_id, view.certain_ids) == 8
    doubted_job = view.jobs[1]
    await confirm_fact(
        account_id,
        doubted_job.id,
        correction=Job(employer="Orchard Works", title="Under Gardener"),
        database=database,
    )
    await remove_fact(account_id, view.skills[1].id, database=database)
    await save_user_fact(account_id, Skill(name="Budding"), database=database)

    checked_view = await view_of(database, account_id)
    assert [job.value for job in checked_view.jobs] == [
        view.jobs[0].value,
        Job(employer="Orchard Works", title="Under Gardener"),
    ]
    assert values(checked_view.skills) == [
        Skill(name="Pruning"),
        Skill(name="Skills"),
        Skill(name="Budding"),
    ]
    assert (checked_view.waiting_count, checked_view.certain_ids) == (1, ())
    confirmed = await read_confirmed_facts(account_id, database=database)
    assert sorted(ids(confirmed)) == sorted(
        fact.id for fact in every_fact(checked_view) if fact.confirmed_at is not None
    )
    assert len(confirmed) == 9
    assert Skill(name="Skills") not in values(confirmed)


async def test_bulk_confirmation_is_all_of_what_was_named_or_none_of_it(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await read(database, account_id, RESUME)
    await read(database, other_id, RESUME)
    phone = ProposedFact(value=Phone(number="+919812345678"), evidence="+91 98123 45678")
    [offered_phone] = await propose_facts(account_id, [phone], database=database)
    view = await view_of(database, account_id)
    theirs = await view_of(database, other_id)
    pruning, grafting, label = view.skills

    for stranger in (label.id, offered_phone.id, theirs.skills[0].id, uuid4()):
        with pytest.raises(ShownFactsChangedError):
            await confirm_at_once(database, account_id, (pruning.id, stranger))
    assert await read_confirmed_facts(account_id, database=database) == ()

    assert await confirm_at_once(database, account_id, (pruning.id, pruning.id)) == 1
    assert await confirm_at_once(database, account_id, (pruning.id, grafting.id)) == 1

    confirmed = ids(await read_confirmed_facts(account_id, database=database))
    assert sorted(confirmed) == sorted((pruning.id, grafting.id))
    assert (await view_of(database, account_id)).skills[2] == label
    assert await view_of(database, other_id) == theirs


async def test_ids_that_a_newer_reading_replaced_are_gone(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    seen = await view_of(database, account_id)
    await read(database, account_id, RESUME, version=2)

    with pytest.raises(ShownFactsChangedError):
        await confirm_at_once(database, account_id, seen.certain_ids)

    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_nothing_named_confirms_nothing(database: Database, account_id: UUID) -> None:
    await read(database, account_id, RESUME)

    assert await confirm_at_once(database, account_id, ()) == 0
    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_more_ids_than_a_resume_can_give_are_refused(
    database: Database, account_id: UUID
) -> None:
    most = tuple(uuid4() for _ in range(CONFIRMED_AT_ONCE_MAX))

    with pytest.raises(ShownFactsChangedError):
        await confirm_at_once(database, account_id, most)
    with pytest.raises(TooManyFactsError):
        await confirm_at_once(database, account_id, (*most, uuid4()))


@pytest.mark.parametrize(("value", "respelled"), NAMED_VALUES)
async def test_a_repeat_is_refused_and_nothing_is_written(
    database: Database, account_id: UUID, value: CareerValue, respelled: CareerValue
) -> None:
    await read(database, account_id, RESUME)
    existing = await found(database, account_id, value)
    other = ProposedFact(value=respelled, evidence="Written a second time")
    [second] = await propose_facts(account_id, [other], database=database)
    before = await view_of(database, account_id)
    attempts: tuple[Callable[[], Awaitable[object]], ...] = (
        lambda: save_user_fact(account_id, respelled, database=database),
        lambda: confirm_fact(account_id, second.id, database=database),
        lambda: confirm_fact(account_id, second.id, correction=value, database=database),
    )

    for attempt in attempts:
        with pytest.raises(RepeatedFactError) as refused:
            await attempt()
        assert refused.value.existing_id == existing.id
        assert str(refused.value) == "the profile already has this"
    assert await view_of(database, account_id) == before


async def test_a_correction_into_another_fact_of_the_profile_is_refused(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    view = await view_of(database, account_id)
    pruning, grafting, _ = view.skills

    with pytest.raises(RepeatedFactError) as refused:
        await confirm_fact(
            account_id, pruning.id, correction=Skill(name="grafting"), database=database
        )

    assert refused.value.existing_id == grafting.id
    assert await view_of(database, account_id) == view


@pytest.mark.parametrize(("value", "respelled"), NAMED_VALUES)
async def test_a_fact_can_be_corrected_to_a_new_spelling_of_itself(
    database: Database, account_id: UUID, value: CareerValue, respelled: CareerValue
) -> None:
    await read(database, account_id, RESUME)
    existing = await found(database, account_id, value)

    corrected = await confirm_fact(account_id, existing.id, correction=respelled, database=database)

    assert corrected.value == respelled
    assert await confirm_fact(account_id, corrected.id, database=database) == corrected


async def test_jobs_and_education_that_read_alike_are_two(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    view = await view_of(database, account_id)

    for value in (view.jobs[0].value, view.education[0].value):
        assert isinstance(value, Job | Education)
        await save_user_fact(account_id, value, database=database)
        await save_user_fact(account_id, value, database=database)

    again = await view_of(database, account_id)
    assert (len(again.jobs), len(again.education)) == (4, 3)


async def test_another_accounts_fact_is_no_repeat_and_cannot_be_reached(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await read(database, other_id, RESUME)
    theirs = await view_of(database, other_id)

    await save_user_fact(account_id, Skill(name="Pruning"), database=database)
    with pytest.raises(FactNotFoundError):
        await confirm_fact(account_id, theirs.skills[1].id, database=database)
    with pytest.raises(FactNotFoundError):
        await remove_fact(account_id, theirs.skills[1].id, database=database)

    mine = await view_of(database, account_id)
    assert values(every_fact(mine)) == [Skill(name="Pruning")]
    assert (mine.resume, mine.unkept) == (None, {})
    assert await view_of(database, other_id) == theirs


def pause_after_the_first_check(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[asyncio.Event, asyncio.Event]:
    """Holds the first writer of a name between its check for a repeat and its commit."""
    checked_once, release = asyncio.Event(), asyncio.Event()
    list_facts = profile_facts.list_facts_including_unconfirmed

    async def list_then_wait(session: AsyncSession, account_id: UUID) -> tuple[Fact, ...]:
        listed = await list_facts(session, account_id)
        if not checked_once.is_set():
            checked_once.set()
            await release.wait()
        return listed

    monkeypatch.setattr(profile_facts, "list_facts_including_unconfirmed", list_then_wait)
    return checked_once, release


@pytest.mark.parametrize(
    "writers", [("correct", "correct"), ("correct", "add"), ("add", "correct"), ("add", "add")]
)
async def test_of_two_writers_of_one_name_at_once_one_is_refused(
    database: Database,
    account_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
    writers: tuple[str, str],
) -> None:
    await read(database, account_id, RESUME)
    waiting = (await view_of(database, account_id)).skills
    budding = Skill(name="Budding")

    def write(writer: str, fact: Fact) -> Awaitable[Fact]:
        if writer == "add":
            return save_user_fact(account_id, budding, database=database)
        return confirm_fact(account_id, fact.id, correction=budding, database=database)

    checked_once, release = pause_after_the_first_check(monkeypatch)
    first = asyncio.ensure_future(write(writers[0], waiting[0]))
    await wait_for(checked_once)
    second = asyncio.ensure_future(write(writers[1], waiting[1]))

    async def second_waits_or_is_through() -> bool:
        return second.done() or await is_blocked_on_a_lock(database)

    await eventually(second_waits_or_is_through)
    release.set()
    written, refused = await asyncio.gather(first, second, return_exceptions=True)

    assert isinstance(written, Fact)
    assert isinstance(refused, RepeatedFactError)
    assert refused.existing_id == written.id
    assert values((await view_of(database, account_id)).skills).count(budding) == 1


async def test_a_skill_added_while_a_reading_finishes_is_not_offered_again(
    database: Database, account_id: UUID
) -> None:
    held = await claim(database, await upload(database, account_id))

    async def both_wait() -> bool:
        return await count_blocked_on_a_lock(database) == 2

    async with database.unit_of_work() as session:
        # A reading that waits for its own row has the account already.
        await session.execute(select(ResumeRecord.id).with_for_update())
        finishing = asyncio.create_task(finish(database, held, RESUME))
        await eventually(lambda: is_blocked_on_a_lock(database))
        adding = asyncio.create_task(
            save_user_fact(account_id, Skill(name="Pruning"), database=database)
        )
        await eventually(both_wait)
    assert await finishing

    with pytest.raises(RepeatedFactError):
        await adding


async def test_the_view_of_an_account_with_nothing(database: Database, account_id: UUID) -> None:
    view = await view_of(database, account_id)

    assert every_fact(view) == ()
    assert (view.resume, view.unkept, view.waiting_count, view.certain_ids) == (None, {}, 0, ())


@pytest.mark.parametrize("state", [ResumeState.WAITING, ResumeState.BEING_READ, ResumeState.FAILED])
async def test_the_view_of_a_resume_that_is_not_read(
    database: Database, account_id: UUID, state: ResumeState
) -> None:
    resume_id = await upload(database, account_id)
    if state is not ResumeState.WAITING:
        held = await claim(database, resume_id)
    if state is ResumeState.FAILED:
        async with database.unit_of_work() as session:
            await resumes.fail_resume_reading(session, held, ReadingFailure.NO_FACTS_FOUND)

    view = await view_of(database, account_id)

    assert view.resume is not None
    assert view.resume.state is state
    assert (every_fact(view), view.unkept) == ((), {})


async def test_a_reading_from_before_facts_were_kept_shows_only_what_it_left_out(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    async with database.unit_of_work() as session:
        await profile_facts.discard_unconfirmed_resume_facts(session, account_id)

    view = await view_of(database, account_id)

    assert every_fact(view) == ()
    assert view.resume is not None
    assert view.unkept == {FactPart.DATES: 1, FactPart.SKILL: 2}


async def test_the_view_shows_the_lines_that_no_fact_uses(
    database: Database, account_id: UUID
) -> None:
    unused = (
        UnusedLines(heading=None, numbers=(1,)),
        UnusedLines(heading=2, numbers=(3, 5)),
    )
    text = "Asha\n EXPERIENCE\nCook,\tBlue Door\nGardener\n  2015 - 2016"
    await read(database, account_id, RESUME.model_copy(update={"unused_lines": unused}), text=text)

    assert (await view_of(database, account_id)).unused == (
        UnusedText(heading=None, lines=("Asha",)),
        UnusedText(heading="EXPERIENCE", lines=("Cook, Blue Door", "2015 - 2016")),
    )


async def test_a_reading_stored_before_unused_lines_were_noted_shows_none(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    async with database.unit_of_work() as session:
        await session.execute(
            update(ResumeRecord).values(facts=ResumeRecord.facts.op("-")("unused_lines"))
        )

    view = await view_of(database, account_id)

    assert (view.unused, view.unkept) == ((), {FactPart.DATES: 1, FactPart.SKILL: 2})


async def test_the_view_does_not_load_the_file_of_the_resume(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    statements: list[str] = []

    def note(connection: object, cursor: object, statement: str, *rest: object) -> None:
        statements.append(statement)

    event.listen(database.engine.sync_engine, "before_cursor_execute", note)
    try:
        await view_of(database, account_id)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", note)

    sent = " ".join(statements)
    assert "resumes.facts" in sent
    assert "resumes.content" not in sent


async def test_a_deleted_account_has_no_view_and_confirms_nothing(
    database: Database, account_id: UUID
) -> None:
    await delete_account(database, account_id)

    with pytest.raises(AccountNotFoundError):
        await view_of(database, account_id)
    with pytest.raises(AccountNotFoundError):
        await confirm_at_once(database, account_id, ())
    with pytest.raises(AccountNotFoundError):
        await save_user_fact(account_id, Skill(name="Pruning"), database=database)


async def test_a_stored_fact_that_does_not_fit_its_model_is_named(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    async with database.unit_of_work() as session:
        await session.execute(
            update(ProfileFactRecord).where(ProfileFactRecord.kind == "skill").values(value={})
        )

    with pytest.raises(UnreadableFactError):
        await view_of(database, account_id)


async def test_bulk_confirmation_amid_other_writes_neither_deadlocks_nor_confirms_the_unseen(
    database: Database, account_id: UUID
) -> None:
    async def confirm_if_there(fact_id: UUID) -> None:
        with suppress(FactNotFoundError):
            await confirm_fact(account_id, fact_id, database=database)

    async def confirm_if_unchanged(fact_ids: Iterable[UUID]) -> bool:
        try:
            await confirm_at_once(database, account_id, fact_ids)
        except ShownFactsChangedError:
            return False
        return True

    for round_number in range(20):
        first, second = round_number * 2 + 10, round_number * 2 + 11
        resume_id = await read(database, account_id, RESUME, version=first)
        seen = await view_of(database, account_id)
        held = await claim(database, await upload(database, account_id, version=second))

        async with asyncio.timeout(30):
            all_of_them, *_ = await asyncio.gather(
                confirm_if_unchanged(seen.certain_ids),
                finish(database, held, RESUME),
                upload(database, account_id, version=first),
                remove(database, account_id, resume_id),
                confirm_if_there(seen.certain_ids[-1]),
                confirm_if_there(seen.certain_ids[0]),
            )

        confirmed = ids(await read_confirmed_facts(account_id, database=database))
        if all_of_them:
            assert set(confirmed) == set(seen.certain_ids)
        else:
            assert set(confirmed) <= {seen.certain_ids[0], seen.certain_ids[-1]}
        for fact in every_fact(await view_of(database, account_id)):
            await remove_fact(account_id, fact.id, database=database)


async def test_bulk_confirmation_locks_facts_in_the_order_they_are_written(
    database: Database, account_id: UUID
) -> None:
    resume = checked(experience=(employment("Orchard Works", position()),), skills=(skill("R"),))
    job, ability = resume_proposals(resume).facts
    # The skill is stored first, so that locking the rows as they lie would take it first.
    await propose_facts(account_id, [ability, job], database=database)
    seen = await view_of(database, account_id)

    async with database.unit_of_work() as session:
        await session.execute(
            select(ProfileFactRecord.id).where(ProfileFactRecord.kind == "job").with_for_update()
        )
        confirming = asyncio.create_task(confirm_at_once(database, account_id, seen.certain_ids))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(
            select(ProfileFactRecord.id)
            .where(ProfileFactRecord.kind == "skill")
            .with_for_update(nowait=True)
        )
    assert await confirming == 2


@pytest.mark.parametrize("removed", [0, 1])
async def test_bulk_confirmation_confirms_nothing_if_one_is_removed_while_it_waits(
    database: Database, account_id: UUID, removed: int
) -> None:
    await read(database, account_id, RESUME)
    seen = await view_of(database, account_id)

    async with database.unit_of_work() as session:
        await profile_facts.delete_fact(session, account_id, seen.certain_ids[removed])
        confirming = asyncio.create_task(confirm_at_once(database, account_id, seen.certain_ids))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(ShownFactsChangedError):
        await confirming
    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_bulk_confirmation_of_an_account_that_is_being_deleted_finds_no_account(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    seen = await view_of(database, account_id)

    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))
        confirming = asyncio.create_task(confirm_at_once(database, account_id, seen.certain_ids))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(AccountNotFoundError):
        await confirming


async def test_the_view_is_not_held_up_by_a_deletion_of_the_account(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id, RESUME)
    before = await view_of(database, account_id)

    async with database.unit_of_work() as session:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))
        async with asyncio.timeout(10):
            assert await view_of(database, account_id) == before

    with pytest.raises(AccountNotFoundError):
        await view_of(database, account_id)


@pytest.mark.parametrize("change", ["newer reading", "deletion of the account"])
async def test_the_view_is_of_one_state_of_the_database(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    await read(database, account_id, RESUME)
    before = await view_of(database, account_id)
    list_facts = profile_facts.list_facts_including_unconfirmed
    changed = False

    async def list_then_change(session: AsyncSession, account_id: UUID) -> tuple[Fact, ...]:
        nonlocal changed
        listed = await list_facts(session, account_id)
        if not changed:
            changed = True
            async with asyncio.timeout(10):
                if change == "newer reading":
                    await read(database, account_id, NEWER_RESUME, version=2)
                else:
                    await delete_account(database, account_id)
        return listed

    monkeypatch.setattr(profile_facts, "list_facts_including_unconfirmed", list_then_change)

    assert await view_of(database, account_id) == before

    assert changed
    if change == "newer reading":
        after = await view_of(database, account_id)
        assert (after.resume, after.unkept) != (before.resume, before.unkept)
        assert values(after.skills) == [Skill(name="Budding")]


async def test_the_count_of_what_waits_is_that_of_the_view(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await read(database, account_id, RESUME)
    await read(database, other_id, RESUME)
    phone = ProposedFact(value=Phone(number="+919812345678"), evidence="+91 98123 45678")
    await propose_facts(account_id, [phone], database=database)
    view = await view_of(database, account_id)
    await confirm_fact(account_id, view.skills[0].id, database=database)

    counted = await count_facts(account_id, database=database)

    assert counted.waiting == (await view_of(database, account_id)).waiting_count
    assert counted.waiting == view.waiting_count - 1
    listed = (
        view.jobs,
        view.education,
        view.skills,
        view.certifications,
        view.languages,
        view.achievements,
        view.links,
    )
    assert counted.listed == sum(map(len, listed))
    assert counted.confirmed == {"skill": 1}
    assert not counted.has_basics
