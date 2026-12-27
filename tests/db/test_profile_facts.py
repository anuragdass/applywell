import asyncio
import json
from dataclasses import asdict, dataclass, field
from uuid import UUID

import pytest
from sqlalchemy import delete, exc, select, text

from applywell.db import profile_facts
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import AccountRecord, ProfileFactRecord
from applywell.db.profile_facts import (
    FactNotFoundError,
    UnreadableFactError,
    confirm_fact,
    list_confirmed_facts,
    list_facts_including_unconfirmed,
    save_user_fact,
)
from applywell.schemas.profile import USER_ONLY_KINDS, FullName, ProposedFact
from applywell.services.fact_repeats import values_to_remember
from tests.conftest import add_account, delete_account, eventually, is_blocked_on_a_lock

NAME = FullName(name="Jane Doe")
ONE_NAME_INDEX = "uq_profile_facts_one_full_name"


@dataclass(frozen=True)
class Row:
    kind: str = "full_name"
    value: object = field(default_factory=lambda: {"name": "Jane Doe"})
    source: str = "user"
    evidence: str | None = None
    confirmed: bool = True
    former_values: object = field(default_factory=list)


async def insert_row(database: Database, account_id: UUID, row: Row) -> UUID:
    async with database.unit_of_work() as session:
        inserted = await session.scalar(
            text(
                "INSERT INTO profile_facts "
                "(account_id, kind, value, former_values, source, evidence, confirmed_at) "
                "VALUES (:account_id, :kind, CAST(:value AS jsonb), "
                "CAST(:former_values AS jsonb), :source, :evidence, "
                "CASE WHEN :confirmed THEN now() END) RETURNING id"
            ),
            asdict(row)
            | {
                "account_id": account_id,
                "value": json.dumps(row.value),
                "former_values": json.dumps(row.former_values),
            },
        )
    assert isinstance(inserted, UUID)
    return inserted


async def save_name(database: Database, account_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await save_user_fact(session, account_id, NAME)


async def save_and_give_up_quickly(database: Database, account_id: UUID, name: str) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("SET LOCAL statement_timeout = 200"))
        await save_user_fact(session, account_id, FullName(name=name))


async def owners(database: Database) -> list[UUID]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(ProfileFactRecord.account_id)))


@pytest.mark.parametrize(
    ("row", "constraint"),
    [
        (Row(source="guess"), "known_source"),
        (Row(source="resume"), "evidence_only_resume"),
        (Row(evidence="quote"), "evidence_only_resume"),
        (Row(confirmed=False), "user_confirmed"),
        (Row(value=["Jane"]), "value_object"),
        (Row(former_values={"name": "Jane"}), "former_values_array"),
        (
            Row(source="resume", evidence="quote", former_values=[{"name": "Jane"}]),
            "former_values_only_from_user",
        ),
        *(
            (
                Row(
                    kind,
                    {},
                    source="resume",
                    evidence="quote",
                    confirmed=confirmed,
                ),
                f"ck_profile_facts_{kind}_from_user",
            )
            for kind in USER_ONLY_KINDS
            for confirmed in (True, False)
        ),
    ],
)
async def test_the_database_refuses_a_fact_that_breaks_its_rules(
    database: Database, account_id: UUID, row: Row, constraint: str
) -> None:
    with pytest.raises(exc.IntegrityError, match=constraint):
        await insert_row(database, account_id, row)


async def test_the_database_holds_one_fact_of_a_single_value_kind(
    database: Database, account_id: UUID
) -> None:
    await insert_row(database, account_id, Row())
    with pytest.raises(exc.IntegrityError, match=ONE_NAME_INDEX):
        await insert_row(database, account_id, Row())


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("full_name", {"name": ""}),
        ("full_name", {"name": "Secret", "extra": "Secret"}),
        ("phone", {"number": "Secret"}),
        ("residence", {"city": "Secret"}),
        ("markets", {"markets": []}),
        ("job_preferences", {"roles": ["Secret"]}),
        ("shoe_size", {"size": "Secret"}),
    ],
)
async def test_a_stored_value_that_no_longer_fits_fails_with_its_id_and_kind_only(
    database: Database, account_id: UUID, kind: str, value: dict[str, object]
) -> None:
    fact_id = await insert_row(database, account_id, Row(kind, value))

    async with database.unit_of_work() as session:
        for read in (list_facts_including_unconfirmed, list_confirmed_facts):
            with pytest.raises(UnreadableFactError) as failed:
                await read(session, account_id)
            assert str(failed.value) == (
                f"the stored fact {fact_id} of kind {kind!r} does not fit its model"
            )
            assert failed.value.__suppress_context__


async def test_an_unreadable_proposal_is_not_confirmed(
    database: Database, account_id: UUID
) -> None:
    unreadable = Row(value={"name": ""}, source="resume", evidence="quote", confirmed=False)
    fact_id = await insert_row(database, account_id, unreadable)

    with pytest.raises(UnreadableFactError):
        async with database.unit_of_work() as session:
            await confirm_fact(session, account_id, fact_id, None, kept_of=values_to_remember)

    async with database.unit_of_work() as session:
        assert await list_confirmed_facts(session, account_id) == ()


async def test_a_kind_with_many_values_keeps_each_one(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    table = ProfileFactRecord.metadata.tables[ProfileFactRecord.__tablename__]
    [index] = [index for index in table.indexes if index.name == ONE_NAME_INDEX]
    async with database.engine.begin() as connection:
        await connection.run_sync(index.drop)
    monkeypatch.setattr(profile_facts, "SINGLE_VALUE_KINDS", ())
    try:
        async with database.unit_of_work() as session:
            proposed = ProposedFact(value=NAME, evidence="quote")
            await profile_facts.add_proposed_facts(session, account_id, [proposed, proposed])
            await save_user_fact(session, account_id, NAME)
            facts = await list_facts_including_unconfirmed(session, account_id)
        assert [fact.source for fact in facts] == ["resume", "resume", "user"]
    finally:
        async with database.unit_of_work() as session:
            await session.execute(delete(ProfileFactRecord))
        async with database.engine.begin() as connection:
            await connection.run_sync(index.create)


async def test_deleting_an_account_removes_its_facts_and_no_others(database: Database) -> None:
    account_id = await add_account(database)
    other_id = await add_account(database, "other@example.com")
    await save_name(database, account_id)
    await save_name(database, other_id)

    await delete_account(database, account_id)

    assert await owners(database) == [other_id]


async def test_a_database_error_does_not_quote_what_was_being_saved(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE profile_facts IN EXCLUSIVE MODE"))
        with pytest.raises(exc.OperationalError) as failed:
            await save_and_give_up_quickly(database, account_id, "Jane Secretsmith")

    assert "INSERT INTO profile_facts" in str(failed.value)
    assert "Secretsmith" not in str(failed.value)
    assert "Secretsmith" not in repr(failed.value)


async def test_a_deletion_that_starts_first_does_not_deadlock_a_save(
    database: Database, account_id: UUID
) -> None:
    await save_name(database, account_id)

    async with database.unit_of_work() as session:
        await session.execute(
            select(AccountRecord.id).where(AccountRecord.id == account_id).with_for_update()
        )
        saving = asyncio.create_task(save_name(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
        await session.execute(delete(AccountRecord).where(AccountRecord.id == account_id))

    with pytest.raises(AccountNotFoundError):
        await saving
    assert await owners(database) == []


async def test_a_deletion_waits_for_a_save_that_is_under_way(
    database: Database, account_id: UUID
) -> None:
    async with database.unit_of_work() as session:
        await save_user_fact(session, account_id, NAME)
        deleting = asyncio.create_task(delete_account(database, account_id))
        await eventually(lambda: is_blocked_on_a_lock(database))
    await deleting

    assert await owners(database) == []


@pytest.mark.parametrize("proposal_first", [True, False])
async def test_an_entry_and_a_proposal_that_overlap_end_with_the_entry(
    database: Database, account_id: UUID, proposal_first: bool
) -> None:
    offered = [ProposedFact(value=FullName(name="From Resume"), evidence="quote")]

    async def propose() -> None:
        async with database.unit_of_work() as session:
            await profile_facts.add_proposed_facts(session, account_id, offered)

    async def enter() -> None:
        await save_name(database, account_id)

    first, second = (propose, enter) if proposal_first else (enter, propose)
    async with database.unit_of_work() as session:
        if first is propose:
            await profile_facts.add_proposed_facts(session, account_id, offered)
        else:
            await save_user_fact(session, account_id, NAME)
        waiting = asyncio.create_task(second())
        await eventually(lambda: is_blocked_on_a_lock(database))
    await waiting

    async with database.unit_of_work() as session:
        [kept] = await list_confirmed_facts(session, account_id)
        assert len(await list_facts_including_unconfirmed(session, account_id)) == 1
    assert (kept.value, kept.source) == (NAME, "user")


async def confirm(database: Database, account_id: UUID, fact_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await confirm_fact(session, account_id, fact_id, None, kept_of=values_to_remember)


async def propose_name(database: Database, account_id: UUID, name: str) -> list[UUID]:
    offered = [ProposedFact(value=FullName(name=name), evidence="quote")]
    async with database.unit_of_work() as session:
        stored = await profile_facts.add_proposed_facts(session, account_id, offered)
    return [fact.id for fact in stored]


async def test_confirming_a_fact_that_is_being_corrected_finds_nothing(
    database: Database, account_id: UUID
) -> None:
    [fact_id] = await propose_name(database, account_id, "From Resume")

    async with database.unit_of_work() as session:
        await confirm_fact(session, account_id, fact_id, NAME, kept_of=values_to_remember)
        confirming = asyncio.create_task(confirm(database, account_id, fact_id))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(FactNotFoundError):
        await confirming


async def test_confirming_a_fact_that_is_being_proposed_anew_finds_nothing(
    database: Database, account_id: UUID
) -> None:
    [fact_id] = await propose_name(database, account_id, "From Resume")
    newer = [ProposedFact(value=NAME, evidence="quote")]

    async with database.unit_of_work() as session:
        await profile_facts.add_proposed_facts(session, account_id, newer)
        confirming = asyncio.create_task(confirm(database, account_id, fact_id))
        await eventually(lambda: is_blocked_on_a_lock(database))

    with pytest.raises(FactNotFoundError):
        await confirming
    async with database.unit_of_work() as session:
        assert await list_confirmed_facts(session, account_id) == ()


async def test_a_proposal_waits_for_a_confirmation_and_then_changes_nothing(
    database: Database, account_id: UUID
) -> None:
    [fact_id] = await propose_name(database, account_id, "From Resume")

    async with database.unit_of_work() as session:
        confirmed = await confirm_fact(
            session, account_id, fact_id, None, kept_of=values_to_remember
        )
        proposing = asyncio.create_task(propose_name(database, account_id, "Jane Doe"))
        await eventually(lambda: is_blocked_on_a_lock(database))

    assert await proposing == []
    async with database.unit_of_work() as session:
        assert await list_confirmed_facts(session, account_id) == (confirmed,)
