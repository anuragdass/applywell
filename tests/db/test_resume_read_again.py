import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import resumes
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.schemas.resumes import ResumeProblem
from applywell.schemas.stored_resumes import (
    ReadAgainOutcome,
    ReadingFailure,
    ResumeClaim,
    ResumeState,
    ResumeSummary,
)
from applywell.services.profile import read_confirmed_facts
from tests.conftest import add_account, delete_account
from tests.db.test_resume_events import event_count
from tests.db.test_resume_facts import NEWER, confirmed_one, facts, finish, read, upload
from tests.db.test_resumes import (
    FIRST,
    READING,
    SECOND,
    claim,
    claimed,
    deleting,
    due,
    fail,
    keep,
    keep_in,
    no_facts,
    overlapped,
    put_back,
    reading_of,
    remove,
    stored_content,
    summary,
    wait,
)
from tests.db.test_resumes import finish as finish_claim


async def shown(database: Database, account_id: UUID) -> ResumeSummary:
    found = await summary(database, account_id)
    assert found is not None
    return found


def reading_again(
    account_id: UUID, resume_id: UUID, uploaded_at: datetime
) -> Callable[[AsyncSession], Awaitable[ReadAgainOutcome]]:
    async def ask(session: AsyncSession) -> ReadAgainOutcome:
        return await resumes.read_resume_again(session, account_id, resume_id, uploaded_at)

    return ask


async def ask_again(database: Database, account_id: UUID, seen: ResumeSummary) -> ReadAgainOutcome:
    async with database.unit_of_work() as session:
        return await reading_again(account_id, seen.id, seen.uploaded_at)(session)


async def finished(database: Database, account_id: UUID) -> ResumeSummary:
    kept = await keep(database, account_id)
    assert await finish_claim(database, await claimed(database, kept.id))
    return await shown(database, account_id)


@pytest.mark.parametrize("failure", [None, *ReadingFailure])
async def test_a_resume_that_was_read_or_failed_in_reading_waits_again_as_a_new_one(
    database: Database, account_id: UUID, failure: ReadingFailure | None
) -> None:
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)
    await (fail(database, held, failure) if failure else finish_claim(database, held))
    seen = await shown(database, account_id)
    events = await event_count(database)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.QUEUED

    now = await shown(database, account_id)
    assert now.id != seen.id
    assert (now.state, now.failure) == (ResumeState.WAITING, None)
    assert (now.file_name, now.uploaded_at) == (seen.file_name, seen.uploaded_at)
    assert await stored_content(database, account_id) == FIRST
    assert await reading_of(database, account_id) is None
    assert await due(database) == [now.id]
    assert (await claimed(database, now.id)).attempt == 1
    assert await event_count(database) == events + 2


@pytest.mark.parametrize("state", ["waiting", "being read", *ResumeProblem])
async def test_nothing_changes_while_a_reading_is_due_or_the_file_cannot_be_read(
    database: Database, account_id: UUID, state: str
) -> None:
    kept = await keep(database, account_id)
    if state != "waiting":
        held = await claimed(database, kept.id)
        if state != "being read":
            await fail(database, held, ResumeProblem(state))
    seen = await shown(database, account_id)
    events = await event_count(database)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.UNCHANGED

    assert await shown(database, account_id) == seen
    assert await event_count(database) == events


@pytest.mark.parametrize("late", [finish_claim, fail, put_back, wait])
async def test_a_claim_on_the_earlier_reading_cannot_write_after_the_request(
    database: Database,
    account_id: UUID,
    late: Callable[[Database, ResumeClaim], Awaitable[bool]],
) -> None:
    kept = await keep(database, account_id)
    stale = await claimed(database, kept.id, lease_seconds=0)
    current = await claimed(database, kept.id)
    await finish_claim(database, current)
    await ask_again(database, account_id, await shown(database, account_id))
    before = await shown(database, account_id)

    for held in (stale, current):
        assert not await late(database, held)

    assert await shown(database, account_id) == before
    assert await claim(database, kept.id) is None


async def test_a_second_request_from_the_same_page_queues_nothing_more(
    database: Database, account_id: UUID
) -> None:
    seen = await finished(database, account_id)
    await ask_again(database, account_id, seen)
    queued = await shown(database, account_id)
    events = await event_count(database)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.UNCHANGED

    assert await shown(database, account_id) == queued
    assert await event_count(database) == events


async def test_a_page_from_before_a_finished_second_reading_is_out_of_date(
    database: Database, account_id: UUID
) -> None:
    seen = await finished(database, account_id)
    await ask_again(database, account_id, seen)
    held = await claimed(database, (await shown(database, account_id)).id)
    await finish_claim(database, held)
    read_again = await shown(database, account_id)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.OUTDATED
    assert await shown(database, account_id) == read_again


async def test_a_page_that_showed_another_file_changes_nothing(
    database: Database, account_id: UUID
) -> None:
    seen = await finished(database, account_id)
    await keep(database, account_id, SECOND)
    held = await claimed(database, (await shown(database, account_id)).id)
    await finish_claim(database, held)
    replacement = await shown(database, account_id)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.REPLACED
    assert await shown(database, account_id) == replacement


async def test_a_removed_resume_is_said_to_be_removed(database: Database, account_id: UUID) -> None:
    seen = await finished(database, account_id)
    await remove(database, account_id)

    assert await ask_again(database, account_id, seen) is ReadAgainOutcome.REMOVED
    assert await summary(database, account_id) is None


@pytest.mark.parametrize("has_one", [False, True])
async def test_no_account_can_have_the_resume_of_another_read(
    database: Database, account_id: UUID, has_one: bool
) -> None:
    owners = await finished(database, account_id)
    other = await add_account(database, "other@example.com")
    if has_one:
        await keep(database, other, SECOND)

    outcome = await ask_again(database, other, owners)

    assert outcome is (ReadAgainOutcome.REPLACED if has_one else ReadAgainOutcome.REMOVED)
    assert await shown(database, account_id) == owners


async def test_a_deleted_account_has_nothing_read(database: Database, account_id: UUID) -> None:
    seen = await finished(database, account_id)
    await delete_account(database, account_id)

    with pytest.raises(AccountNotFoundError):
        await ask_again(database, account_id, seen)


async def test_earlier_facts_stay_until_the_second_reading_replaces_them(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    await confirmed_one(database, account_id, "language")
    confirmed = await read_confirmed_facts(account_id, database=database)
    before = await facts(database, account_id)

    await ask_again(database, account_id, await shown(database, account_id))

    assert await facts(database, account_id) == before
    queued = await shown(database, account_id)
    assert await finish(database, await claimed(database, queued.id), NEWER)
    after = await facts(database, account_id)
    assert await read_confirmed_facts(account_id, database=database) == confirmed
    old = {fact.id for fact in before if not fact.confirmed_at}
    assert old.isdisjoint(fact.id for fact in after)
    assert [fact for fact in after if not fact.confirmed_at]


async def test_a_second_reading_that_fails_loses_nothing_and_can_be_asked_again(
    database: Database, account_id: UUID
) -> None:
    await read(database, account_id)
    await confirmed_one(database, account_id, "language")
    before = await facts(database, account_id)
    await ask_again(database, account_id, await shown(database, account_id))
    queued = await shown(database, account_id)

    await fail(database, await claimed(database, queued.id), ReadingFailure.AI_UNUSABLE)

    assert await facts(database, account_id) == before
    assert (await shown(database, account_id)).can_be_read_again


async def test_requests_made_at_once_queue_one_reading(
    database: Database, account_id: UUID
) -> None:
    seen = await finished(database, account_id)

    outcomes = await asyncio.gather(*(ask_again(database, account_id, seen) for _ in range(6)))

    assert sorted(outcomes) == [ReadAgainOutcome.QUEUED, *[ReadAgainOutcome.UNCHANGED] * 5]


@pytest.mark.parametrize("change", ["upload", "removal", "deletion"])
async def test_a_change_waits_for_a_request_under_way(
    database: Database, account_id: UUID, change: str
) -> None:
    seen = await finished(database, account_id)
    changes: dict[str, Callable[[], Awaitable[object]]] = {
        "upload": lambda: keep(database, account_id, SECOND),
        "removal": lambda: remove(database, account_id, seen.id),
        "deletion": lambda: delete_account(database, account_id),
    }
    ask = reading_again(account_id, seen.id, seen.uploaded_at)

    second = await overlapped(database, ask, changes[change])

    assert second.result() is not True
    if change == "removal":
        assert (await shown(database, account_id)).state is ResumeState.WAITING


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        ("upload", ReadAgainOutcome.REPLACED),
        ("removal", ReadAgainOutcome.REMOVED),
        ("request", ReadAgainOutcome.UNCHANGED),
    ],
)
async def test_a_request_waits_for_a_change_under_way_and_judges_what_it_left(
    database: Database, account_id: UUID, change: str, outcome: ReadAgainOutcome
) -> None:
    seen = await finished(database, account_id)

    async def first(session: AsyncSession) -> None:
        match change:
            case "upload":
                await keep_in(session, account_id, SECOND)
            case "removal":
                await resumes.remove_resume(session, account_id, seen.id)
            case _:
                await reading_again(account_id, seen.id, seen.uploaded_at)(session)

    second = await overlapped(database, first, lambda: ask_again(database, account_id, seen))

    assert second.result() is outcome


async def test_a_request_during_an_account_deletion_is_turned_away(
    database: Database, account_id: UUID
) -> None:
    seen = await finished(database, account_id)

    second = await overlapped(
        database, deleting(account_id), lambda: ask_again(database, account_id, seen)
    )

    with pytest.raises(AccountNotFoundError):
        second.result()


async def test_a_request_waits_for_a_finish_under_way(database: Database, account_id: UUID) -> None:
    kept = await keep(database, account_id)
    held = await claimed(database, kept.id)

    async def finishing(session: AsyncSession) -> None:
        await resumes.finish_resume_reading(session, held, READING, no_facts)

    second = await overlapped(database, finishing, lambda: ask_again(database, account_id, kept))

    assert second.result() is ReadAgainOutcome.QUEUED


@pytest.mark.parametrize("same_file", [True, False])
async def test_only_another_file_discards_the_facts_at_once_after_a_failed_reading(
    database: Database, account_id: UUID, same_file: bool
) -> None:
    await read(database, account_id)
    await confirmed_one(database, account_id, "language")
    confirmed = await read_confirmed_facts(account_id, database=database)
    before = await facts(database, account_id)
    await ask_again(database, account_id, await shown(database, account_id))
    queued = await shown(database, account_id)
    await fail(database, await claimed(database, queued.id), ReadingFailure.AI_UNUSABLE)

    sent = await upload(database, account_id, version=1 if same_file else 2)

    after = await facts(database, account_id)
    assert after == (before if same_file else tuple(fact for fact in before if fact.confirmed_at))
    assert await finish(database, await claimed(database, sent), NEWER)
    final = await facts(database, account_id)
    assert await read_confirmed_facts(account_id, database=database) == confirmed
    assert {fact.id for fact in before if not fact.confirmed_at}.isdisjoint(
        fact.id for fact in final
    )
