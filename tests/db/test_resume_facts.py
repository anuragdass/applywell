import asyncio
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager, suppress
from functools import partial
from uuid import UUID

import pytest
from sqlalchemy import Connection, Result, Select, delete, event, exc, select, text, update
from sqlalchemy.orm import ORMExecuteState, Session

from applywell.db import profile_facts
from applywell.db.connection import Database
from applywell.db.models import EventRecord, ProfileFactRecord, ResumeRecord
from applywell.db.profile_facts import FactNotFoundError
from applywell.db.resumes import claim_resume_reading, finish_resume_reading, remove_resume
from applywell.schemas.career import Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, Fact, FullName, ProposedFact
from applywell.schemas.resume_facts import CheckedResume, Doubt
from applywell.schemas.stored_resumes import ResumeClaim, ResumeReading
from applywell.services.fact_repeats import values_to_remember
from applywell.services.profile import (
    RepeatedFactError,
    confirm_fact,
    read_confirmed_facts,
    read_facts_including_unconfirmed,
    remove_fact,
    save_user_fact,
)
from applywell.services.resume_proposals import not_yet_confirmed, resume_proposals
from applywell.services.resumes import keep_resume
from tests.conftest import add_account, eventually, is_blocked_on_a_lock
from tests.proposed_facts import propose_facts
from tests.services.checked_resumes import checked, employment, named, position, skill

RESUME = checked(
    experience=(employment("Orchard Works", position(highlights=("Grew pears",))),),
    skills=(skill("Pruning", Doubt.MAY_BE_A_LABEL), skill("Grafting")),
    languages=(named("Marathi"),),
)
NEWER = checked(
    experience=(employment("Orchard Works", position(highlights=("Grew plums",))),),
    skills=(skill("PRUNING"), skill("Budding")),
    languages=(named("Marathi"),),
)
JOB = Job(employer="Orchard Works", title="Gardener", highlights=("Grew pears",))


async def upload(database: Database, account_id: UUID, version: int = 1) -> UUID:
    content = f"%PDF-1.7 {version}".encode()
    return (await keep_resume(account_id, "cv.pdf", content, database=database)).id


async def claim(database: Database, resume_id: UUID) -> ResumeClaim:
    async with database.unit_of_work() as session:
        held = await claim_resume_reading(session, resume_id, 60)
    assert held is not None
    return held


async def finish(
    database: Database, held: ResumeClaim, resume: CheckedResume = RESUME, text: str = "text"
) -> bool:
    proposals = resume_proposals(resume)
    async with database.unit_of_work() as session:
        return await finish_resume_reading(
            session,
            held,
            ResumeReading(text=text, facts=resume),
            partial(not_yet_confirmed, proposals.facts),
        )


async def read(
    database: Database,
    account_id: UUID,
    resume: CheckedResume = RESUME,
    version: int = 1,
    text: str = "text",
) -> UUID:
    resume_id = await upload(database, account_id, version)
    assert await finish(database, await claim(database, resume_id), resume, text)
    return resume_id


async def reset_to_unread(database: Database) -> UUID:
    """The only stored resume, due to be read again with its facts still there."""
    async with database.unit_of_work() as session:
        resume_id = await session.scalar(
            update(ResumeRecord)
            .values(
                read_at=None,
                extracted_text=None,
                facts=None,
                next_reading_at=ResumeRecord.uploaded_at,
            )
            .returning(ResumeRecord.id)
        )
    assert isinstance(resume_id, UUID)
    return resume_id


async def remove(database: Database, account_id: UUID, resume_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await remove_resume(session, account_id, resume_id)


async def facts(database: Database, account_id: UUID) -> tuple[Fact, ...]:
    found = await read_facts_including_unconfirmed(account_id, database=database)
    # Ids increase in the order the facts were written, which is the resume's.
    return tuple(sorted(found, key=lambda fact: fact.id))


async def confirmed_one(database: Database, account_id: UUID, kind: str) -> ConfirmedFact:
    offered = next(f for f in await facts(database, account_id) if f.value.kind == kind)
    return await confirm_fact(account_id, offered.id, database=database)


def names(found: tuple[Fact, ...]) -> list[str]:
    return [fact.value.name for fact in found if isinstance(fact.value, Skill)]


async def test_a_finished_reading_leaves_unconfirmed_facts_in_the_resumes_order(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)

    found = await facts(database, account_id)

    assert [fact.value for fact in found] == [
        JOB,
        Skill(name="Pruning"),
        Skill(name="Grafting"),
        Language(name="Marathi"),
    ]
    assert [(fact.source, fact.confirmed_at) for fact in found] == [("resume", None)] * 4
    assert [fact.evidence for fact in found] == [
        "Gardener",
        "Skills: Pruning",
        "Skills: Grafting",
        "Marathi",
    ]
    assert found[1].doubts == (Doubt.MAY_BE_A_LABEL,)
    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_confirming_clears_the_doubts_with_and_without_a_correction(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    [job, pruning, *_] = await facts(database, account_id)

    as_read = await confirm_fact(account_id, pruning.id, database=database)
    corrected = await confirm_fact(
        account_id, job.id, correction=Job(employer="Orchard", title="Gardener"), database=database
    )

    assert (as_read.doubts, as_read.source, as_read.evidence) == ((), "resume", "Skills: Pruning")
    assert (corrected.doubts, corrected.source, corrected.evidence) == ((), "user", None)
    assert set(await read_confirmed_facts(account_id, database=database)) == {as_read, corrected}


async def test_the_database_refuses_a_confirmed_fact_with_an_open_doubt(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)

    with pytest.raises(exc.IntegrityError, match="ck_profile_facts_confirmed_without_doubts"):
        async with database.unit_of_work() as session:
            await session.execute(
                update(ProfileFactRecord)
                .where(ProfileFactRecord.kind == "skill")
                .values(confirmed_at=ProfileFactRecord.created_at)
            )


async def test_replacing_and_removing_a_resume_removes_only_its_unconfirmed_facts(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await read(database, other_id)
    theirs = await facts(database, other_id)
    for removes in (True, False):
        resume_id = await read(database, account_id, version=1 if removes else 3)
        if removes:
            kept = await confirmed_one(database, account_id, "language")
            typed = await save_user_fact(account_id, FullName(name="Asha"), database=database)
            await remove(database, account_id, resume_id)
        else:
            await upload(database, account_id, version=4)

        assert [fact.id for fact in await facts(database, account_id)] == [kept.id, typed.id]
        assert await facts(database, other_id) == theirs


async def test_uploading_the_same_file_again_changes_no_fact(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    before = await facts(database, account_id)

    await upload(database, account_id)
    await keep_resume(account_id, "renamed.pdf", b"%PDF-1.7 1", database=database)

    assert await facts(database, account_id) == before


async def test_a_removal_of_a_file_that_was_replaced_keeps_the_new_files_facts(
    database: Database, account_id: UUID
) -> None:
    old = await read(database, account_id)
    await read(database, account_id, NEWER, version=2)
    before = await facts(database, account_id)

    await remove(database, account_id, old)

    assert await facts(database, account_id) == before


async def test_a_new_reading_offers_only_what_is_not_confirmed(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    found = await facts(database, account_id)
    kept = [await confirm_fact(account_id, fact.id, database=database) for fact in found[:2]]

    await read(database, account_id, NEWER, version=2)

    offered = [fact for fact in await facts(database, account_id) if fact.confirmed_at is None]
    assert [fact.value for fact in offered] == [
        Job(employer="Orchard Works", title="Gardener", highlights=("Grew plums",)),
        Skill(name="Budding"),
        Language(name="Marathi"),
    ]
    assert set(await read_confirmed_facts(account_id, database=database)) == set(kept)


async def test_a_removed_fact_can_be_offered_by_another_file(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    grafting = (await facts(database, account_id))[2]
    await remove_fact(account_id, grafting.id, database=database)

    await read(database, account_id, version=2)

    assert names(await facts(database, account_id)) == ["Pruning", "Grafting"]


async def test_a_reading_is_written_once(database: Database, account_id: UUID) -> None:
    held = await claim(database, await upload(database, account_id))

    outcomes = await asyncio.gather(*(finish(database, held) for _ in range(5)))

    assert sorted(outcomes) == [False, False, False, False, True]
    assert not await finish(database, held)
    assert len(await facts(database, account_id)) == 4


@pytest.mark.parametrize("loss", ["replaced", "removed", "claimed again"])
async def test_a_reading_whose_claim_is_lost_writes_no_fact(
    database: Database, account_id: UUID, loss: str
) -> None:
    await read(database, account_id)
    held = await claim(database, await upload(database, account_id, version=2))
    match loss:
        case "replaced":
            await upload(database, account_id, version=3)
        case "removed":
            await remove(database, account_id, held.resume_id)
        case _:
            async with database.unit_of_work() as session:
                await session.execute(
                    update(ResumeRecord).values(
                        next_reading_at=ResumeRecord.uploaded_at, leased_until=None
                    )
                )
            await claim(database, held.resume_id)

    assert not await finish(database, held, NEWER)

    assert await facts(database, account_id) == ()


@contextmanager
def failing_on(database: Database, statement_start: str) -> Generator[None]:
    def fail(connection: Connection, cursor: object, statement: str, *rest: object) -> None:
        if statement.startswith(statement_start):
            raise ConnectionAbortedError

    event.listen(database.engine.sync_engine, "before_cursor_execute", fail)
    try:
        yield
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", fail)


@pytest.mark.parametrize(
    "step",
    [
        "UPDATE resumes",
        "DELETE FROM profile_facts",
        "INSERT INTO profile_facts",
        "INSERT INTO account_events",
    ],
)
async def test_a_finish_that_breaks_off_leaves_neither_half(
    database: Database, account_id: UUID, step: str
) -> None:
    held = await claim(database, await upload(database, account_id))
    async with database.unit_of_work() as session:
        await session.execute(delete(EventRecord))

    with failing_on(database, step), pytest.raises(exc.StatementError):
        await finish(database, held)

    async with database.unit_of_work() as session:
        assert await session.scalar(select(ResumeRecord.read_at)) is None
        assert await session.scalar(select(EventRecord.id)) is None
    assert await facts(database, account_id) == ()
    assert await finish(database, held)
    assert len(await facts(database, account_id)) == 4


async def test_many_facts_are_written_by_one_statement(
    database: Database, account_id: UUID
) -> None:
    resume = checked(
        experience=tuple(employment(f"Employer {number}", position()) for number in range(30)),
        skills=tuple(skill(f"Skill {number}") for number in range(100)),
    )
    held = await claim(database, await upload(database, account_id))
    written: list[str] = []

    def note(connection: Connection, cursor: object, statement: str, *rest: object) -> None:
        if statement.startswith("INSERT INTO profile_facts"):
            written.append(statement)

    event.listen(database.engine.sync_engine, "before_cursor_execute", note)
    try:
        assert await finish(database, held, resume)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", note)

    assert len(written) == 1
    values = [fact.value for fact in await facts(database, account_id)]
    assert values == [proposal.value for proposal in resume_proposals(resume).facts]
    assert len(values) == 130


def reversing_the_rows(state: ORMExecuteState) -> Result[tuple[object, ...]] | None:
    if not state.is_insert:
        return None
    rows = state.invoke_statement().freeze()
    rows.data = rows.data[::-1]
    return rows()


async def test_facts_come_back_in_the_resumes_order_whatever_order_the_database_returns(
    database: Database, account_id: UUID
) -> None:
    proposals = resume_proposals(RESUME).facts
    event.listen(Session, "do_orm_execute", reversing_the_rows)
    try:
        stored = await propose_facts(account_id, proposals, database=database)
    finally:
        event.remove(Session, "do_orm_execute", reversing_the_rows)

    assert [fact.value for fact in stored] == [proposal.value for proposal in proposals]


async def test_discarding_locks_facts_in_the_order_they_are_written(
    database: Database, account_id: UUID
) -> None:
    resume = checked(experience=(employment("Orchard Works", position()),), skills=(skill("R"),))
    job, ability = resume_proposals(resume).facts
    # The skill is stored first, so that reading the rows as they lie would lock it first.
    await propose_facts(account_id, [ability, job], database=database)

    async def discard() -> None:
        async with database.unit_of_work() as session:
            await profile_facts.discard_unconfirmed_resume_facts(session, account_id)

    def locking(kind: str) -> Select[UUID]:
        return select(ProfileFactRecord.id).where(ProfileFactRecord.kind == kind)

    async with database.unit_of_work() as session:
        await session.execute(locking("job").with_for_update())
        discarding = asyncio.create_task(discard())
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(locking("skill").with_for_update(nowait=True))
    await discarding

    assert await facts(database, account_id) == ()


async def test_publishing_for_another_account_is_not_held_up_by_a_finish_that_waits(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await read(database, account_id)
    pruning = (await facts(database, account_id))[1]
    held = await claim(database, await reset_to_unread(database))

    async with database.unit_of_work() as session:
        await profile_facts.confirm_fact(
            session, account_id, pruning.id, None, kept_of=values_to_remember
        )
        finishing = asyncio.create_task(finish(database, held))
        await eventually(lambda: is_blocked_on_a_lock(database))
        async with asyncio.timeout(5):
            await upload(database, other_id)
    assert await finishing


async def test_doubts_of_a_fact_that_an_account_holds_once_follow_what_replaces_it(
    database: Database, account_id: UUID
) -> None:
    async def propose(*doubts: Doubt) -> Fact:
        proposal = ProposedFact(value=FullName(name="Asha"), evidence="Asha", doubts=doubts)
        [stored] = await propose_facts(account_id, [proposal], database=database)
        return stored

    first = await propose(Doubt.LINES_SHARED)
    second = await propose(Doubt.VALUE_ACROSS_LINES)
    typed = await save_user_fact(account_id, FullName(name="Asha Rao"), database=database)

    assert first.doubts == (Doubt.LINES_SHARED,)
    assert (second.doubts, second.id != first.id) == ((Doubt.VALUE_ACROSS_LINES,), True)
    assert (typed.doubts, typed.source) == ((), "user")


async def test_a_refused_write_of_facts_quotes_nothing(
    database: Database, account_id: UUID
) -> None:
    proposals = resume_proposals(checked(skills=(skill("Secretsmithing"),)))

    async with database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE profile_facts IN SHARE MODE"))
        async with database.unit_of_work() as other:
            await other.execute(text("SET LOCAL statement_timeout = 200"))
            with pytest.raises(exc.OperationalError) as failed:
                await profile_facts.add_proposed_facts(other, account_id, proposals.facts)
            await other.rollback()

    assert "INSERT INTO profile_facts" in str(failed.value)
    assert "Secretsmithing" not in str(failed.value) + repr(failed.value)


@pytest.mark.parametrize("operation", ["finish", "upload", "removal"])
@pytest.mark.parametrize("correction", [None, Skill(name="Secateurs")])
async def test_a_confirmation_under_way_is_waited_for_and_kept(
    database: Database, account_id: UUID, operation: str, correction: Skill | None
) -> None:
    resume_id = await read(database, account_id)
    pruning = (await facts(database, account_id))[1]
    change: dict[str, Callable[[], Awaitable[object]]] = {
        "upload": lambda: upload(database, account_id, version=2),
        "removal": lambda: remove(database, account_id, resume_id),
    }
    if operation == "finish":
        held = await claim(database, await reset_to_unread(database))
        change["finish"] = lambda: finish(database, held)

    async with database.unit_of_work() as session:
        kept = await profile_facts.confirm_fact(
            session, account_id, pruning.id, correction, kept_of=values_to_remember
        )
        waiting = asyncio.ensure_future(change[operation]())
        await eventually(lambda: is_blocked_on_a_lock(database))
    await waiting

    assert await read_confirmed_facts(account_id, database=database) == (kept,)
    offered = names(tuple(f for f in await facts(database, account_id) if f.confirmed_at is None))
    assert offered == (["Grafting"] if operation == "finish" else [])


async def test_a_fact_typed_while_a_reading_finishes_waits_and_is_not_kept_twice(
    database: Database, account_id: UUID
) -> None:
    held = await claim(database, await upload(database, account_id))
    reading = ResumeReading(text="text", facts=RESUME)
    offer = partial(not_yet_confirmed, resume_proposals(RESUME).facts)

    async with database.unit_of_work() as session:
        assert await finish_resume_reading(session, held, reading, offer)
        typing = asyncio.ensure_future(
            save_user_fact(account_id, Skill(name="Grafting"), database=database)
        )
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(RepeatedFactError):
        await typing
    assert names(await facts(database, account_id)) == ["Pruning", "Grafting"]


async def test_a_confirmation_of_a_fact_that_is_being_discarded_finds_nothing(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    pruning = (await facts(database, account_id))[1]

    async with database.unit_of_work() as session:
        await profile_facts.discard_unconfirmed_resume_facts(session, account_id)
        confirming = asyncio.ensure_future(confirm_fact(account_id, pruning.id, database=database))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(FactNotFoundError):
        await confirming


async def test_finishes_uploads_removals_and_confirmations_at_once_do_not_deadlock(
    database: Database, account_id: UUID
) -> None:
    async def confirm_if_there(fact_id: UUID) -> None:
        with suppress(FactNotFoundError):
            await confirm_fact(account_id, fact_id, database=database)

    for round_number in range(20):
        first, second = round_number * 2 + 10, round_number * 2 + 11
        resume_id = await read(database, account_id, version=first)
        held = await claim(database, await upload(database, account_id, version=second))
        assert await finish(database, held)
        offered = [f for f in await facts(database, account_id) if f.confirmed_at is None]
        held = await claim(database, await reset_to_unread(database))

        async with asyncio.timeout(30):
            await asyncio.gather(
                finish(database, held, NEWER),
                upload(database, account_id, version=first),
                remove(database, account_id, held.resume_id),
                remove(database, account_id, resume_id),
                *(confirm_if_there(fact.id) for fact in offered),
            )

        for fact in await facts(database, account_id):
            await remove_fact(account_id, fact.id, database=database)
