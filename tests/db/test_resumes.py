import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, exc, func, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, ResumeRecord
from applywell.db.resumes import (
    UnreadableResumeError,
    claim_resume_reading,
    due_resume_ids,
    fail_resume_reading,
    find_resume_summary,
    finish_resume_reading,
    keep_resume,
    load_claimed_resume_file,
    load_resume_file,
    load_resume_reading,
    put_back_failed_resume_reading,
    remove_resume,
    wait_to_read_resume,
)
from applywell.schemas.profile import ProposedFact, SettledFact
from applywell.schemas.resume_facts import CheckedResume, Doubt, DoubtedFact, Evidence
from applywell.schemas.resumes import MEBIBYTE, ResumeProblem
from applywell.schemas.stored_resumes import (
    RESUME_FAILURES,
    NewResume,
    ReadingWait,
    ResumeClaim,
    ResumeFailure,
    ResumeReading,
    ResumeState,
    ResumeSummary,
)
from tests.conftest import (
    add_account,
    database_time,
    delete_account,
    eventually,
    is_blocked_on_a_lock,
)
from tests.error_text import assert_says_nothing_of

LEASE_SECONDS = 60
FIRST = b"%PDF-first made-up resume"
SECOND = b"%PDF-second made-up resume"
SKILL = DoubtedFact(value="Pruning", evidence=Evidence(text="Pruning", start=0, end=7))
READING = ResumeReading(
    text="Pruning",
    facts=CheckedResume(
        full_name=None,
        email=None,
        phone=None,
        residence=None,
        links=(),
        experience=(),
        education=(),
        skills=(SKILL,),
        certifications=(),
        languages=(),
        instructions_found=False,
        dropped=(),
    ),
)


@pytest.fixture
async def other_id(database: Database) -> UUID:
    return await add_account(database, "other@example.com")


def no_facts(settled: Sequence[SettledFact]) -> Sequence[ProposedFact]:
    return ()


def new_resume(content: bytes = FIRST, file_name: str = "cv.pdf") -> NewResume:
    return NewResume(format="pdf", file_name=file_name, content=content)


async def keep_in(
    session: AsyncSession, account_id: UUID, content: bytes = FIRST, file_name: str = "cv.pdf"
) -> ResumeSummary:
    resume = new_resume(content, file_name)
    return await keep_resume(session, account_id, resume, hashlib.sha256(content).digest())


async def keep(
    database: Database, account_id: UUID, content: bytes = FIRST, file_name: str = "cv.pdf"
) -> ResumeSummary:
    async with database.unit_of_work() as session:
        return await keep_in(session, account_id, content, file_name)


async def summary(database: Database, account_id: UUID) -> ResumeSummary | None:
    async with database.unit_of_work() as session:
        return await find_resume_summary(session, account_id)


async def state_of(database: Database, account_id: UUID) -> ResumeState:
    found = await summary(database, account_id)
    assert found is not None
    return found.state


async def stored_content(database: Database, account_id: UUID) -> bytes | None:
    async with database.unit_of_work() as session:
        found = await load_resume_file(session, account_id)
    return None if found is None else found.content


async def reading_of(database: Database, account_id: UUID) -> ResumeReading | None:
    async with database.unit_of_work() as session:
        return await load_resume_reading(session, account_id)


async def remove(database: Database, account_id: UUID, resume_id: UUID | None = None) -> bool:
    if resume_id is None:
        found = await summary(database, account_id)
        resume_id = uuid4() if found is None else found.id
    async with database.unit_of_work() as session:
        return await remove_resume(session, account_id, resume_id)


async def claim(
    database: Database, resume_id: UUID, lease_seconds: float = LEASE_SECONDS
) -> ResumeClaim | None:
    async with database.unit_of_work() as session:
        return await claim_resume_reading(session, resume_id, lease_seconds)


async def claimed(
    database: Database, resume_id: UUID, lease_seconds: float = LEASE_SECONDS
) -> ResumeClaim:
    held = await claim(database, resume_id, lease_seconds)
    assert held is not None
    return held


async def finish(database: Database, held: ResumeClaim) -> bool:
    async with database.unit_of_work() as session:
        return await finish_resume_reading(session, held, READING, no_facts)


async def fail(
    database: Database, held: ResumeClaim, failure: ResumeFailure = ResumeProblem.DAMAGED
) -> bool:
    async with database.unit_of_work() as session:
        return await fail_resume_reading(session, held, failure)


async def put_back(database: Database, held: ResumeClaim, delay_seconds: float = 0) -> bool:
    async with database.unit_of_work() as session:
        return await put_back_failed_resume_reading(session, held, delay_seconds)


async def wait(database: Database, held: ResumeClaim, delay_seconds: float = 0) -> bool:
    async with database.unit_of_work() as session:
        return await wait_to_read_resume(session, held, ReadingWait(stated_seconds=delay_seconds))


async def due(database: Database) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await due_resume_ids(session, 10))


async def overlapped[FirstT, SecondT](
    database: Database,
    first: Callable[[AsyncSession], Awaitable[FirstT]],
    second: Callable[[], Awaitable[SecondT]],
) -> asyncio.Task[SecondT]:
    async def run() -> SecondT:
        return await second()

    async with database.unit_of_work() as session:
        await first(session)
        waiting = asyncio.create_task(run())
        await eventually(lambda: is_blocked_on_a_lock(database))
    await asyncio.wait([waiting])
    return waiting


def deleting(account_id: UUID) -> Callable[[AsyncSession], Awaitable[object]]:
    async def delete_in(session: AsyncSession) -> None:
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))

    return delete_in


async def test_a_kept_resume_waits_to_be_read(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)

    assert await summary(database, account_id) == kept
    assert (kept.file_name, kept.format, kept.size_bytes) == ("cv.pdf", "pdf", len(FIRST))
    assert (kept.state, kept.failure) == (ResumeState.WAITING, None)
    assert await stored_content(database, account_id) == FIRST
    assert await reading_of(database, account_id) is None
    assert await due(database) == [kept.id]


async def test_a_claimed_resume_is_being_read_and_then_read(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    held = await claimed(database, kept.id)

    assert (held.resume_id, held.attempt) == (kept.id, 1)
    assert await state_of(database, account_id) is ResumeState.BEING_READ
    assert await due(database) == []
    assert await claim(database, kept.id) is None
    async with database.unit_of_work() as session:
        file = await load_claimed_resume_file(session, held)
    assert file is not None
    assert file.content == FIRST
    assert await finish(database, held)
    assert await state_of(database, account_id) is ResumeState.READ
    assert await reading_of(database, account_id) == READING
    assert await due(database) == []
    assert await claim(database, kept.id) is None


async def test_a_doubt_about_a_skill_is_stored_with_it(
    database: Database, account_id: UUID
) -> None:
    marked = SKILL.model_copy(update={"doubts": (Doubt.MAY_BE_A_LABEL,)})
    facts = READING.facts.model_copy(update={"skills": (marked,)})
    reading = READING.model_copy(update={"facts": facts})
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)

    async with database.unit_of_work() as session:
        assert await finish_resume_reading(session, held, reading, no_facts)

    assert await reading_of(database, account_id) == reading


@pytest.mark.parametrize("failure", RESUME_FAILURES)
async def test_every_reason_for_a_final_failure_is_kept(
    database: Database, account_id: UUID, failure: ResumeFailure
) -> None:
    kept = await keep(database, account_id)

    assert await fail(database, await claimed(database, kept.id), failure)

    found = await summary(database, account_id)
    assert found is not None
    assert (found.state, found.failure) == (ResumeState.FAILED, failure)
    assert await due(database) == []
    assert await claim(database, kept.id) is None


async def test_a_reading_that_was_put_back_waits_until_it_is_due(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    assert await put_back(database, await claimed(database, kept.id), delay_seconds=60)

    assert await state_of(database, account_id) is ResumeState.WAITING
    assert await due(database) == []
    assert await claim(database, kept.id) is None


async def test_attempts_are_counted_until_a_final_result(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    await put_back(database, await claimed(database, kept.id))
    await claimed(database, kept.id, lease_seconds=0)

    assert (await claimed(database, kept.id)).attempt == 3


async def test_only_the_current_claim_writes(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)
    stale = await claimed(database, kept.id, lease_seconds=0)
    assert await state_of(database, account_id) is ResumeState.WAITING
    assert await due(database) == [kept.id]

    current = await claimed(database, kept.id)

    assert not await finish(database, stale)
    assert not await fail(database, stale)
    assert not await put_back(database, stale)
    async with database.unit_of_work() as session:
        assert await load_claimed_resume_file(session, stale) is None
    assert await state_of(database, account_id) is ResumeState.BEING_READ
    assert await finish(database, current)
    assert not await fail(database, current)
    assert await state_of(database, account_id) is ResumeState.READ


async def test_a_claim_cannot_write_to_another_resume(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    mine = await claimed(database, (await keep(database, account_id)).id)
    theirs = await keep(database, other_id)
    forged = mine.model_copy(update={"resume_id": theirs.id})

    assert not await finish(database, forged)
    assert await state_of(database, other_id) is ResumeState.WAITING


async def test_due_resumes_come_oldest_first_and_within_the_limit(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    first = await keep(database, account_id)
    second = await keep(database, other_id)

    assert await due(database) == [first.id, second.id]
    async with database.unit_of_work() as session:
        assert await due_resume_ids(session, 1) == [first.id]


async def test_another_file_replaces_the_resume_and_all_that_was_read_from_it(
    database: Database, account_id: UUID
) -> None:
    earlier = await keep(database, account_id)
    await finish(database, await claimed(database, earlier.id))

    later = await keep(database, account_id, SECOND, "new.pdf")

    assert later.id != earlier.id
    assert (later.file_name, later.state) == ("new.pdf", ResumeState.WAITING)
    assert later.uploaded_at > earlier.uploaded_at
    assert await stored_content(database, account_id) == SECOND
    assert await reading_of(database, account_id) is None
    assert await due(database) == [later.id]
    assert (await claimed(database, later.id)).attempt == 1


async def test_a_late_reading_of_a_replaced_resume_changes_nothing(
    database: Database, account_id: UUID
) -> None:
    earlier = await claimed(database, (await keep(database, account_id)).id)
    later = await keep(database, account_id, SECOND)

    assert not await finish(database, earlier)
    assert not await fail(database, earlier)
    assert not await put_back(database, earlier)
    assert await summary(database, account_id) == later


@pytest.mark.parametrize("stage", ["waiting", "being read", "read"])
async def test_the_same_file_again_starts_no_second_reading(
    database: Database, account_id: UUID, stage: str
) -> None:
    kept = await keep(database, account_id)
    held = None
    if stage != "waiting":
        held = await claimed(database, kept.id)
    if stage == "read":
        assert held is not None
        await finish(database, held)
    before = await summary(database, account_id)
    assert before is not None

    again = await keep(database, account_id, FIRST, "renamed.pdf")

    assert again == before.model_copy(update={"file_name": "renamed.pdf"})
    assert await summary(database, account_id) == again
    if stage == "being read":
        assert held is not None
        assert await finish(database, held)


async def test_the_same_file_after_a_failure_is_a_new_attempt(
    database: Database, account_id: UUID
) -> None:
    failed = await keep(database, account_id)
    await fail(database, await claimed(database, failed.id))

    again = await keep(database, account_id)

    assert again.id != failed.id
    assert (again.state, again.failure) == (ResumeState.WAITING, None)
    assert (await claimed(database, again.id)).attempt == 1


async def test_an_account_sees_and_changes_only_its_own_resume(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    mine = await keep(database, account_id)
    await finish(database, await claimed(database, mine.id))

    assert await summary(database, other_id) is None
    assert await stored_content(database, other_id) is None
    assert await reading_of(database, other_id) is None
    theirs = await keep(database, other_id, SECOND)
    assert theirs.id != mine.id
    await remove(database, other_id)

    assert await stored_content(database, account_id) == FIRST
    assert await state_of(database, account_id) is ResumeState.READ


async def test_removing_a_resume_leaves_none_and_can_be_repeated(
    database: Database, account_id: UUID
) -> None:
    held = await claimed(database, (await keep(database, account_id)).id)

    await remove(database, account_id)
    await remove(database, account_id)

    assert await summary(database, account_id) is None
    assert not await finish(database, held)


async def test_a_resume_goes_with_its_account(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    await keep(database, account_id)
    theirs = await keep(database, other_id)

    await delete_account(database, account_id)

    assert await due(database) == [theirs.id]


async def test_nothing_is_kept_or_removed_for_an_account_that_does_not_exist(
    database: Database,
) -> None:
    gone = uuid4()

    with pytest.raises(AccountNotFoundError):
        await keep(database, gone)
    with pytest.raises(AccountNotFoundError):
        await remove(database, gone)


@pytest.mark.parametrize("already_stored", [False, True], ids=["no resume", "a resume"])
@pytest.mark.parametrize("order", [(FIRST, SECOND), (SECOND, FIRST), (FIRST, FIRST)])
async def test_two_uploads_at_once_leave_the_later_one(
    database: Database, account_id: UUID, already_stored: bool, order: tuple[bytes, bytes]
) -> None:
    if already_stored:
        await keep(database, account_id, b"%PDF-earlier")
    earlier, later = order

    second = await overlapped(
        database,
        lambda session: keep_in(session, account_id, earlier),
        lambda: keep(database, account_id, later),
    )

    assert await stored_content(database, account_id) == later
    assert await due(database) == [second.result().id]


async def test_an_upload_during_a_claim_replaces_the_claimed_resume(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)
    held: list[ResumeClaim | None] = []

    async def claim_in(session: AsyncSession) -> None:
        held.append(await claim_resume_reading(session, kept.id, LEASE_SECONDS))

    second = await overlapped(database, claim_in, lambda: keep(database, account_id, SECOND))

    [stale] = held
    assert stale is not None
    assert not await finish(database, stale)
    assert await summary(database, account_id) == second.result()


async def test_a_claim_during_an_upload_finds_the_earlier_resume_gone(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    second = await overlapped(
        database,
        lambda session: keep_in(session, account_id, SECOND),
        lambda: claim(database, kept.id),
    )

    assert second.result() is None
    assert await state_of(database, account_id) is ResumeState.WAITING


async def test_a_removal_during_a_claim_removes_the_resume(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    second = await overlapped(
        database,
        lambda session: claim_resume_reading(session, kept.id, LEASE_SECONDS),
        lambda: remove(database, account_id),
    )

    second.result()
    assert await summary(database, account_id) is None


async def test_a_claim_during_a_removal_gets_nothing(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)

    second = await overlapped(
        database,
        lambda session: remove_resume(session, account_id, kept.id),
        lambda: claim(database, kept.id),
    )

    assert second.result() is None
    assert await summary(database, account_id) is None


async def test_an_upload_during_a_removal_is_kept(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)

    second = await overlapped(
        database,
        lambda session: remove_resume(session, account_id, kept.id),
        lambda: keep(database, account_id, SECOND),
    )

    assert await summary(database, account_id) == second.result()


@pytest.mark.parametrize(
    ("content", "removed"), [(FIRST, True), (SECOND, False)], ids=["same file", "another file"]
)
async def test_a_removal_during_an_upload_removes_only_the_file_it_names(
    database: Database, account_id: UUID, content: bytes, removed: bool
) -> None:
    await keep(database, account_id)

    second = await overlapped(
        database,
        lambda session: keep_in(session, account_id, content),
        lambda: remove(database, account_id),
    )

    assert second.result() is removed
    assert await stored_content(database, account_id) == (None if removed else content)


async def test_a_removal_of_a_file_that_was_replaced_keeps_the_new_one(
    database: Database, account_id: UUID
) -> None:
    old = await keep(database, account_id)
    new = await keep(database, account_id, SECOND)

    assert not await remove(database, account_id, old.id)
    assert await summary(database, account_id) == new
    assert await remove(database, account_id, new.id)
    assert await remove(database, account_id, new.id)


@pytest.mark.parametrize("operation", ["upload", "removal"])
async def test_an_account_deletion_that_starts_first_turns_the_other_change_away(
    database: Database, account_id: UUID, operation: str
) -> None:
    await keep(database, account_id)
    change = {
        "upload": lambda: keep(database, account_id, SECOND),
        "removal": lambda: remove(database, account_id),
    }[operation]

    second = await overlapped(database, deleting(account_id), change)

    with pytest.raises(AccountNotFoundError):
        second.result()
    assert await due(database) == []


@pytest.mark.parametrize("operation", ["upload", "replacement", "removal", "claim"])
async def test_an_account_deletion_waits_for_a_change_under_way(
    database: Database, account_id: UUID, operation: str
) -> None:
    kept = await keep(database, account_id) if operation != "upload" else None

    async def change(session: AsyncSession) -> None:
        match operation:
            case "removal":
                assert kept is not None
                await remove_resume(session, account_id, kept.id)
            case "claim":
                assert kept is not None
                await claim_resume_reading(session, kept.id, LEASE_SECONDS)
            case _:
                await keep_in(session, account_id, SECOND)

    second = await overlapped(database, change, lambda: delete_account(database, account_id))

    second.result()
    assert await due(database) == []
    assert await summary(database, account_id) is None


async def test_a_claim_during_an_account_deletion_gets_nothing(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)

    second = await overlapped(database, deleting(account_id), lambda: claim(database, kept.id))

    assert second.result() is None


async def test_many_changes_at_once_leave_at_most_one_resume(
    database: Database, account_id: UUID
) -> None:
    changes = [keep(database, account_id, FIRST) for _ in range(4)]
    changes += [keep(database, account_id, SECOND) for _ in range(4)]

    await asyncio.gather(*changes, *(remove(database, account_id) for _ in range(4)))

    async with database.unit_of_work() as session:
        assert await session.scalar(text("SELECT count(*) FROM resumes")) in (0, 1)


_LEASE_END = func.now() + timedelta(days=1)
_DUE = ResumeRecord.next_reading_at
_READ: dict[str, object] = {
    "read_at": func.now(),
    "next_reading_at": None,
    "extracted_text": "text",
    "facts": {},
}


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"format": "odt"}, "known_format"),
        ({"file_name": ""}, "named"),
        ({"size_bytes": ResumeRecord.size_bytes + 1}, "size_of_content"),
        ({"sha256": b"short"}, "sha256_length"),
        ({"unfinished_claims": -1}, "claims_counted"),
        ({"next_reading_at": None}, "due_until_final"),
        ({"failure": "damaged"}, "due_until_final"),
        ({"failure": "bored", "next_reading_at": None}, "known_failure"),
        ({"leased_until": _LEASE_END, "unfinished_claims": 1}, "lease_of_a_claim"),
        ({"leased_until": _DUE}, "lease_of_a_claim"),
        ({"extracted_text": "text"}, "whole_result"),
        ({"read_at": func.now(), "next_reading_at": None}, "whole_result"),
        (_READ | {"failure": "damaged"}, "one_outcome"),
        (_READ | {"facts": []}, "facts_object"),
    ],
)
async def test_the_table_refuses_an_impossible_row(
    database: Database, account_id: UUID, changes: dict[str, object], constraint: str
) -> None:
    await keep(database, account_id)

    with pytest.raises(exc.IntegrityError, match=f"ck_resumes_{constraint}"):
        async with database.unit_of_work() as session:
            await session.execute(update(ResumeRecord).values(changes))


async def test_the_table_holds_one_resume_per_account(database: Database, account_id: UUID) -> None:
    await keep(database, account_id)

    with pytest.raises(exc.IntegrityError, match="uq_resumes_account_id"):
        async with database.unit_of_work() as session:
            await session.execute(
                text(
                    "INSERT INTO resumes "
                    "(account_id, file_name, format, size_bytes, content, sha256) "
                    "SELECT account_id, file_name, format, size_bytes, content, sha256 "
                    "FROM resumes"
                )
            )


async def test_a_stored_result_that_fits_no_model_is_named_and_not_quoted(
    database: Database, account_id: UUID
) -> None:
    await keep(database, account_id)
    async with database.unit_of_work() as session:
        await session.execute(
            text(
                "UPDATE resumes SET read_at = now(), next_reading_at = NULL, "
                "extracted_text = 'Secretsmith', facts = '{\"skills\": \"Secretsmith\"}'"
            )
        )

    with pytest.raises(UnreadableResumeError) as failed:
        await reading_of(database, account_id)

    assert str(account_id) in str(failed.value)
    assert "Secretsmith" not in str(failed.value)
    assert failed.value.__cause__ is None
    assert failed.value.__suppress_context__


async def test_a_wait_gives_the_attempt_back_and_holds_the_resume_for_later(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)

    assert await wait(database, held, delay_seconds=60)

    assert await state_of(database, account_id) is ResumeState.WAITING
    assert await due(database) == []
    assert not await wait(database, held)


async def test_only_the_current_claim_can_wait(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)
    stale = await claimed(database, kept.id, lease_seconds=0)
    await claimed(database, kept.id, lease_seconds=0)

    assert not await wait(database, stale)
    assert (await claimed(database, kept.id)).attempt == 3


async def test_a_row_that_a_check_refuses_is_not_quoted(
    database: Database, account_id: UUID
) -> None:
    resume = new_resume(b"%PDF-Secretsmith", "Secretsmith.pdf")

    with pytest.raises(exc.IntegrityError, match="ck_resumes_sha256_length") as failed:
        async with database.unit_of_work() as session:
            await keep_resume(session, account_id, resume, b"not a hash")

    assert_says_nothing_of(failed.value, "Secretsmith")


async def test_facts_that_the_database_refuses_are_not_quoted(
    database: Database, account_id: UUID
) -> None:
    held = await claimed(database, (await keep(database, account_id)).id)
    facts = READING.facts.model_copy(
        update={"skills": (DoubtedFact(value="Secretsmith\x00", evidence=SKILL.evidence),)}
    )
    unchecked = ResumeReading.model_construct(text="Secretsmith", facts=facts)

    with pytest.raises(exc.DataError, match="SQLSTATE 22P05") as failed:
        async with database.unit_of_work() as session:
            await finish_resume_reading(session, held, unchecked, no_facts)

    assert_says_nothing_of(failed.value, "Secretsmith")


async def test_a_claim_that_the_database_refuses_is_named(
    database: Database, account_id: UUID
) -> None:
    kept = await keep(database, account_id)
    async with database.unit_of_work() as session:
        await session.execute(update(ResumeRecord).values(unfinished_claims=2**31 - 1))

    with pytest.raises(exc.DataError, match="NumericValueOutOfRange") as failed:
        await claim(database, kept.id)

    assert_says_nothing_of(failed.value, "Secretsmith")


@pytest.mark.parametrize("read", ["summary", "file", "claimed file", "same file again"])
async def test_a_stored_row_that_fits_no_model_is_named(
    database: Database, account_id: UUID, read: str
) -> None:
    held = await claimed(database, (await keep(database, account_id)).id)

    async def read_in(session: AsyncSession) -> object:
        match read:
            case "summary":
                return await find_resume_summary(session, account_id)
            case "file":
                return await load_resume_file(session, account_id)
            case "claimed file":
                return await load_claimed_resume_file(session, held)
            case _:
                return await keep_in(session, account_id)

    async def spoil_and_read() -> None:
        async with database.unit_of_work() as session:
            # Undone with the transaction, which the error ends.
            await session.execute(
                text("ALTER TABLE resumes DROP CONSTRAINT ck_resumes_known_format")
            )
            await session.execute(update(ResumeRecord).values(format="odt"))
            await read_in(session)

    with pytest.raises(UnreadableResumeError):
        await spoil_and_read()


@pytest.mark.parametrize(
    ("read", "index"),
    [
        (lambda session, _: due_resume_ids(session, 10), "ix_resumes_next_reading_at"),
        (find_resume_summary, "uq_resumes_account_id"),
    ],
    ids=["due", "state"],
)
async def test_the_frequent_reads_use_an_index_and_leave_the_file_alone(
    database: Database,
    account_id: UUID,
    read: Callable[[AsyncSession, UUID], Awaitable[object]],
    index: str,
) -> None:
    await keep(database, account_id)
    statements: list[tuple[str, dict[str, object]]] = []

    def record(
        connection: object,
        cursor: object,
        statement: str,
        parameters: dict[str, object],
        *_: object,
    ) -> None:
        statements.append((statement, parameters))

    event.listen(database.engine.sync_engine, "before_cursor_execute", record)
    try:
        async with database.unit_of_work() as session:
            await read(session, account_id)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", record)

    [(statement, parameters)] = statements
    for column in ("content", "extracted_text", "facts", "sha256"):
        assert f"resumes.{column}" not in statement
    async with database.unit_of_work() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        connection = await session.connection()
        plan = await connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)
        assert index in "\n".join(plan.scalars())


async def test_a_file_of_the_largest_size_comes_back_byte_for_byte(
    database: Database, account_id: UUID
) -> None:
    content = b"%PDF-" + hashlib.shake_256(b"made up").digest(10 * MEBIBYTE - 5)

    kept = await keep(database, account_id, content)

    assert kept.size_bytes == 10 * MEBIBYTE
    assert await stored_content(database, account_id) == content


async def test_a_lease_lasts_as_long_as_asked(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)

    before = await database_time(database)
    held = await claimed(database, kept.id, lease_seconds=3600)

    lease = timedelta(seconds=3600)
    assert before + lease <= held.leased_until <= await database_time(database) + lease
