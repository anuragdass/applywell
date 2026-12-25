import asyncio
from collections.abc import Set as AbstractSet
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, exc, select, text

from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, SkippedQuestionRecord
from applywell.db.profile_facts import save_user_fact
from applywell.db.skipped_questions import add_skipped_questions, list_skipped_questions
from applywell.schemas.profile import SKIPPABLE_KINDS, BasicFact, SkippableKind, WorkEligibility
from tests.conftest import add_account, delete_account, eventually, is_blocked_on_a_lock

INDIA: SkippableKind = "work_eligibility_india"
US: SkippableKind = "work_eligibility_us"
BOTH: frozenset[SkippableKind] = frozenset({INDIA, US})
ANSWER = WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)


async def skip(database: Database, account_id: UUID, kinds: AbstractSet[SkippableKind]) -> None:
    async with database.unit_of_work() as session:
        await add_skipped_questions(session, account_id, kinds)


async def insert_row(database: Database, account_id: UUID, kind: str) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            text("INSERT INTO skipped_questions (account_id, kind) VALUES (:account_id, :kind)"),
            {"account_id": account_id, "kind": kind},
        )


async def rows(database: Database) -> dict[tuple[UUID, str], datetime]:
    async with database.unit_of_work() as session:
        records = await session.scalars(select(SkippedQuestionRecord))
        return {(record.account_id, record.kind): record.skipped_at for record in records}


@pytest.mark.parametrize("kind", SKIPPABLE_KINDS)
async def test_the_database_holds_every_kind_that_can_be_skipped(
    database: Database, account_id: UUID, kind: str
) -> None:
    await insert_row(database, account_id, kind)

    assert set(await rows(database)) == {(account_id, kind)}


@pytest.mark.parametrize("kind", [*BasicFact, "work_eligibility_uk", ""])
async def test_the_database_refuses_a_kind_that_cannot_be_skipped(
    database: Database, account_id: UUID, kind: str
) -> None:
    with pytest.raises(exc.IntegrityError, match="ck_skipped_questions_known_kind"):
        await insert_row(database, account_id, kind)


async def test_the_database_holds_one_skip_of_a_kind_for_an_account(
    database: Database, account_id: UUID
) -> None:
    await insert_row(database, account_id, US)

    with pytest.raises(exc.IntegrityError, match="pk_skipped_questions"):
        await insert_row(database, account_id, US)


async def test_skipping_again_keeps_the_first_time_and_adds_what_is_new(
    database: Database, account_id: UUID
) -> None:
    await skip(database, account_id, {US})
    first = await rows(database)

    await skip(database, account_id, BOTH)

    later = await rows(database)
    assert later[account_id, US] == first[account_id, US]
    assert later[account_id, INDIA] > first[account_id, US]
    await skip(database, account_id, BOTH)
    assert await rows(database) == later


async def test_no_questions_write_nothing(database: Database, account_id: UUID) -> None:
    await skip(database, account_id, frozenset())

    assert await rows(database) == {}


@pytest.mark.parametrize("kinds", [BOTH, frozenset[SkippableKind]()])
async def test_nothing_is_skipped_for_an_account_that_does_not_exist(
    database: Database, kinds: frozenset[SkippableKind]
) -> None:
    with pytest.raises(AccountNotFoundError):
        await skip(database, uuid4(), kinds)

    assert await rows(database) == {}


async def test_each_account_has_only_its_own_skips_and_loses_them_when_deleted(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    await skip(database, account_id, {US})
    await skip(database, other_id, {INDIA})

    async with database.unit_of_work() as session:
        assert (await list_skipped_questions(session, account_id)).kinds == {US}
        assert (await list_skipped_questions(session, other_id)).kinds == {INDIA}

    await delete_account(database, account_id)

    assert set(await rows(database)) == {(other_id, INDIA)}


@pytest.mark.parametrize("given", [(INDIA, US), (US, INDIA)])
async def test_two_skips_at_once_do_not_deadlock(
    database: Database, account_id: UUID, given: tuple[SkippableKind, ...]
) -> None:
    # A keys view is a set that keeps the order it was given.
    kinds = dict.fromkeys(given).keys()
    # The holder is a skip that has written the first row of the one order and not yet the second.
    async with database.unit_of_work() as holder:
        await add_skipped_questions(holder, account_id, {INDIA})
        skipping = asyncio.create_task(skip(database, account_id, kinds))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await add_skipped_questions(holder, account_id, {US})
    await skipping

    assert set(await rows(database)) == {(account_id, INDIA), (account_id, US)}


@pytest.mark.parametrize("first", ["skip", "answer"])
async def test_a_skip_and_an_answer_being_saved_do_not_wait_for_each_other(
    database: Database, account_id: UUID, first: str
) -> None:
    async def answer() -> None:
        async with database.unit_of_work() as session:
            await save_user_fact(session, account_id, ANSWER)

    async with database.unit_of_work() as session:
        if first == "skip":
            await add_skipped_questions(session, account_id, {US})
            second = answer()
        else:
            await save_user_fact(session, account_id, ANSWER)
            second = skip(database, account_id, {US})
        async with asyncio.timeout(5):
            await second

    assert set(await rows(database)) == {(account_id, US)}


async def test_a_deletion_that_starts_first_does_not_deadlock_a_skip(
    database: Database, account_id: UUID
) -> None:
    await skip(database, account_id, {US})

    async with database.unit_of_work() as session:
        await session.execute(
            select(AccountRecord.id).where(AccountRecord.id == account_id).with_for_update()
        )
        skipping = asyncio.create_task(skip(database, account_id, BOTH))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))

    with pytest.raises(AccountNotFoundError):
        await skipping
    assert await rows(database) == {}


async def test_a_deletion_waits_for_a_skip_that_is_being_saved(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await add_skipped_questions(session, account_id, BOTH)
        deleting = asyncio.create_task(delete_account(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await deleting

    assert await rows(database) == {}
