import asyncio
import logging
from collections.abc import Callable, Collection, Coroutine
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import exc, select
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db import profile_facts, skipped_questions
from applywell.db.accounts import AccountNotFoundError
from applywell.db.connection import Database
from applywell.db.models import EventRecord
from applywell.db.profile_facts import FactKindMismatchError, FactNotFoundError, UnreadableFactError
from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
    BasicFact,
    Basics,
    ConfirmedFact,
    Fact,
    FactValue,
    FullName,
    JobPreferences,
    Market,
    Markets,
    Phone,
    ProposableValue,
    ProposedFact,
    Residence,
    SkippableKind,
    WorkEligibility,
    work_eligibility_kind,
)
from applywell.services.profile import (
    RepeatedMarketError,
    confirm_fact,
    find_missing_basics,
    find_missing_work_eligibility,
    find_work_eligibility_to_ask,
    read_confirmed_facts,
    read_facts_including_unconfirmed,
    read_job_preferences,
    read_work_eligibility_questions,
    remove_fact,
    save_basics,
    save_job_preferences,
    save_user_fact,
    save_work_eligibility,
    should_ask_for_job_preferences,
    skip_questions,
)
from applywell.services.resumes import skip_resume_unless_stored
from tests.conftest import (
    TEST_APPLICATION_NAME,
    add_account,
    count_blocked_on_a_lock,
    eventually,
)
from tests.db.test_profile_facts import Row, insert_row
from tests.proposed_facts import propose_facts

NAME = FullName(name="Jane Secretsmith")
OTHER_NAME = FullName(name="Janet Otherperson")
PHONE = Phone(number="+14155552671")
RESIDENCE = Residence(city="Secretville", country="IN")
MARKETS = Markets(markets=frozenset({"us", "india"}))
VALUES: tuple[ProposableValue, ...] = (NAME, PHONE, RESIDENCE, MARKETS)
US_ANSWER = WorkEligibility.for_market("us", authorized=False, needs_sponsorship=True)
INDIA_ANSWER = WorkEligibility.for_market("india", authorized=True, needs_sponsorship=False)
ANSWERS = (US_ANSWER, INDIA_ANSWER)
PREFERENCES = JobPreferences(
    roles=("C++ Developer", ".NET Engineer", "डेटा इंजीनियर"),
    levels=frozenset({"senior", "entry", "lead"}),
    workplaces=frozenset({"remote", "onsite", "hybrid"}),
    cities=("Secretville", "Zürich"),
    open_to_relocation=True,
    companies_to_avoid=("Secret Company",),
)
OTHER_PREFERENCES = JobPreferences(
    roles=("Gardener",), workplaces=frozenset({"onsite"}), open_to_relocation=False
)
TYPED_VALUES: tuple[FactValue, ...] = (*VALUES, *ANSWERS, PREFERENCES)


@pytest.fixture
async def other_id(database: Database) -> UUID:
    return await add_account(database, "other@example.com")


def proposal(value: ProposableValue, evidence: str = "Secret quote") -> ProposedFact:
    return ProposedFact(value=value, evidence=evidence)


async def propose(database: Database, account_id: UUID, value: ProposableValue) -> Fact:
    [fact] = await propose_facts(account_id, [proposal(value)], database=database)
    return fact


async def stored(database: Database, account_id: UUID) -> tuple[Fact, ...]:
    return await read_facts_including_unconfirmed(account_id, database=database)


@pytest.mark.parametrize("value", TYPED_VALUES)
async def test_a_value_the_person_typed_is_confirmed_and_read_back_as_saved(
    database: Database, account_id: UUID, value: FactValue
) -> None:
    saved = await save_user_fact(account_id, value, database=database)

    assert (saved.value, saved.source, saved.evidence) == (value, "user", None)
    assert await stored(database, account_id) == (Fact.model_validate(saved.model_dump()),)
    assert await read_confirmed_facts(account_id, database=database) == (saved,)


@pytest.mark.parametrize("value", VALUES)
async def test_a_proposal_is_read_back_unconfirmed_and_never_as_confirmed(
    database: Database, account_id: UUID, value: ProposableValue
) -> None:
    proposed = await propose(database, account_id, value)

    assert (proposed.value, proposed.source, proposed.confirmed_at) == (value, "resume", None)
    assert proposed.evidence == "Secret quote"
    assert await stored(database, account_id) == (proposed,)
    assert await read_confirmed_facts(account_id, database=database) == ()


async def test_typing_again_replaces_the_fact_under_a_new_id(
    database: Database, account_id: UUID
) -> None:
    first = await save_user_fact(account_id, NAME, database=database)

    second = await save_user_fact(account_id, OTHER_NAME, database=database)

    assert second.id != first.id
    assert second.created_at == first.created_at
    assert second.updated_at > first.updated_at
    assert [fact.value for fact in await stored(database, account_id)] == [OTHER_NAME]


@pytest.mark.parametrize("value", TYPED_VALUES)
async def test_typing_the_same_value_again_changes_nothing(
    database: Database, account_id: UUID, value: FactValue
) -> None:
    first = await save_user_fact(account_id, value, database=database)

    second = await save_user_fact(account_id, value, database=database)

    assert second == first
    assert await read_confirmed_facts(account_id, database=database) == (first,)


@pytest.mark.parametrize("value", VALUES)
async def test_proposing_the_same_fact_again_changes_nothing(
    database: Database, account_id: UUID, value: ProposableValue
) -> None:
    first = await propose(database, account_id, value)

    second = await propose(database, account_id, value)

    assert second == first
    assert await stored(database, account_id) == (first,)
    assert (await confirm_fact(account_id, first.id, database=database)).id == first.id


async def test_the_same_value_with_other_evidence_is_a_new_proposal(
    database: Database, account_id: UUID
) -> None:
    first = await propose(database, account_id, NAME)

    [second] = await propose_facts(account_id, [proposal(NAME, "another quote")], database=database)

    assert second.id != first.id
    assert await stored(database, account_id) == (second,)


async def test_typing_what_was_proposed_confirms_it_with_its_evidence(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    saved = await save_user_fact(account_id, NAME, database=database)

    assert (saved.id, saved.source, saved.evidence) == (proposed.id, "resume", "Secret quote")
    assert await read_confirmed_facts(account_id, database=database) == (saved,)


async def test_typing_what_was_confirmed_from_the_resume_leaves_it_as_it_is(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)
    confirmed = await confirm_fact(account_id, proposed.id, database=database)

    assert await save_user_fact(account_id, NAME, database=database) == confirmed


@pytest.mark.parametrize("confirmed_from", ["user", "resume"])
async def test_correcting_a_confirmed_fact_makes_a_new_one_confirmed_now(
    database: Database, account_id: UUID, confirmed_from: str
) -> None:
    if confirmed_from == "user":
        old = await save_user_fact(account_id, NAME, database=database)
    else:
        proposed = await propose(database, account_id, NAME)
        old = await confirm_fact(account_id, proposed.id, database=database)

    new = await confirm_fact(account_id, old.id, correction=OTHER_NAME, database=database)

    assert (new.value, new.source, new.evidence) == (OTHER_NAME, "user", None)
    assert new.id != old.id
    assert new.confirmed_at > old.confirmed_at
    assert new.confirmed_at == new.updated_at
    assert await read_confirmed_facts(account_id, database=database) == (new,)
    with pytest.raises(FactNotFoundError):
        await confirm_fact(account_id, old.id, database=database)


async def test_what_the_person_types_replaces_a_proposal(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    saved = await save_user_fact(account_id, OTHER_NAME, database=database)

    assert (saved.source, saved.evidence) == ("user", None)
    assert [fact.id for fact in await stored(database, account_id)] == [saved.id]
    with pytest.raises(FactNotFoundError):
        await confirm_fact(account_id, proposed.id, database=database)


@pytest.mark.parametrize("confirmed_from", ["user", "resume"])
async def test_a_proposal_never_changes_what_the_person_confirmed(
    database: Database, account_id: UUID, confirmed_from: str
) -> None:
    if confirmed_from == "user":
        kept = await save_user_fact(account_id, NAME, database=database)
    else:
        proposed = await propose(database, account_id, NAME)
        kept = await confirm_fact(account_id, proposed.id, database=database)

    offered = await propose_facts(account_id, [proposal(OTHER_NAME)], database=database)

    assert offered == ()
    assert await read_confirmed_facts(account_id, database=database) == (kept,)
    assert len(await stored(database, account_id)) == 1


async def test_a_newer_proposal_replaces_an_unconfirmed_one_under_a_new_id(
    database: Database, account_id: UUID
) -> None:
    first = await propose(database, account_id, NAME)

    second = await propose(database, account_id, OTHER_NAME)

    assert second.id != first.id
    assert await stored(database, account_id) == (second,)
    with pytest.raises(FactNotFoundError):
        await confirm_fact(account_id, first.id, database=database)


async def test_the_first_of_two_proposals_for_one_fact_is_kept(
    database: Database, account_id: UUID
) -> None:
    offered = await propose_facts(
        account_id,
        [proposal(NAME, "first"), proposal(PHONE), proposal(OTHER_NAME, "second")],
        database=database,
    )

    assert [fact.value for fact in offered] == [NAME, PHONE]
    assert offered == await stored(database, account_id)


async def test_no_proposals_change_nothing(database: Database, account_id: UUID) -> None:
    assert await propose_facts(account_id, [], database=database) == ()
    assert await stored(database, account_id) == ()


async def test_confirming_a_proposal_as_it_is_keeps_its_source_and_evidence(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    confirmed = await confirm_fact(account_id, proposed.id, database=database)
    again = await confirm_fact(account_id, proposed.id, database=database)

    assert (confirmed.id, confirmed.source) == (proposed.id, "resume")
    assert confirmed.evidence == "Secret quote"
    assert again == confirmed
    assert await read_confirmed_facts(account_id, database=database) == (confirmed,)


async def test_a_correction_that_changes_nothing_is_a_plain_confirmation(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    confirmed = await confirm_fact(account_id, proposed.id, correction=NAME, database=database)

    assert (confirmed.id, confirmed.source, confirmed.evidence) == (
        proposed.id,
        "resume",
        "Secret quote",
    )


async def test_a_corrected_proposal_becomes_the_persons_own(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    confirmed = await confirm_fact(
        account_id, proposed.id, correction=OTHER_NAME, database=database
    )

    assert (confirmed.value, confirmed.source, confirmed.evidence) == (OTHER_NAME, "user", None)
    assert confirmed.id != proposed.id
    assert await read_confirmed_facts(account_id, database=database) == (confirmed,)
    assert len(await stored(database, account_id)) == 1


async def test_a_correction_cannot_change_the_kind_of_a_fact(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, NAME)

    with pytest.raises(FactKindMismatchError):
        await confirm_fact(account_id, proposed.id, correction=PHONE, database=database)

    assert await stored(database, account_id) == (proposed,)


async def test_a_removed_fact_is_gone(database: Database, account_id: UUID) -> None:
    saved = await save_user_fact(account_id, NAME, database=database)
    await save_user_fact(account_id, PHONE, database=database)

    await remove_fact(account_id, saved.id, database=database)

    assert [fact.value for fact in await stored(database, account_id)] == [PHONE]
    with pytest.raises(FactNotFoundError):
        await remove_fact(account_id, saved.id, database=database)


async def test_each_account_sees_and_changes_only_its_own_facts(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    mine = await save_user_fact(account_id, NAME, database=database)
    theirs = await propose(database, other_id, OTHER_NAME)

    assert [fact.id for fact in await stored(database, account_id)] == [mine.id]
    assert await read_confirmed_facts(other_id, database=database) == ()
    for attempt in (
        confirm_fact(account_id, theirs.id, database=database),
        confirm_fact(account_id, theirs.id, correction=NAME, database=database),
        confirm_fact(account_id, theirs.id, correction=PHONE, database=database),
        remove_fact(account_id, theirs.id, database=database),
        remove_fact(account_id, uuid4(), database=database),
    ):
        with pytest.raises(FactNotFoundError):
            await attempt
    assert await stored(database, other_id) == (theirs,)


# The newer account repeats, so that a read across accounts would meet the older one's row first.
async def test_repeating_a_save_reads_back_only_the_accounts_own_fact(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    theirs = await save_user_fact(account_id, NAME, database=database)
    mine = await save_user_fact(other_id, OTHER_NAME, database=database)

    repeated = await save_user_fact(other_id, OTHER_NAME, database=database)

    assert repeated == mine
    assert await read_confirmed_facts(account_id, database=database) == (theirs,)


async def test_repeating_a_proposal_reads_back_only_the_accounts_own_fact(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    [theirs] = await propose_facts(account_id, [proposal(NAME, "their quote")], database=database)
    mine = await propose(database, other_id, OTHER_NAME)

    repeated = await propose(database, other_id, OTHER_NAME)

    assert repeated == mine
    assert await stored(database, account_id) == (theirs,)


async def test_missing_basics_count_only_confirmed_facts(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    for value in VALUES:
        await save_user_fact(other_id, value, database=database)
    everything = (BasicFact.FULL_NAME, BasicFact.PHONE, BasicFact.RESIDENCE, BasicFact.MARKETS)

    proposed = await propose(database, account_id, NAME)
    assert (await find_missing_basics(account_id, database=database)).missing == everything

    await confirm_fact(account_id, proposed.id, database=database)
    await save_user_fact(account_id, RESIDENCE, database=database)
    assert (await find_missing_basics(account_id, database=database)).missing == (
        BasicFact.PHONE,
        BasicFact.MARKETS,
    )

    assert (await find_missing_basics(other_id, database=database)).missing == ()


async def test_saves_of_one_fact_at_the_same_time_leave_one(
    database: Database, account_id: UUID
) -> None:
    names = [FullName(name=f"Person {letter}") for letter in "abcdefgh"]

    saved = await asyncio.gather(
        *(save_user_fact(account_id, name, database=database) for name in names)
    )

    [kept] = await stored(database, account_id)
    assert kept.value in names
    assert kept.id in {fact.id for fact in saved}


async def test_a_proposal_racing_the_persons_entry_always_loses(
    database: Database, account_id: UUID
) -> None:
    for _ in range(10):
        await asyncio.gather(
            propose_facts(account_id, [proposal(NAME)], database=database),
            save_user_fact(account_id, OTHER_NAME, database=database),
            propose_facts(account_id, [proposal(NAME)], database=database),
        )

        [kept] = await stored(database, account_id)
        assert (kept.value, kept.source) == (OTHER_NAME, "user")
        assert isinstance(
            (await read_confirmed_facts(account_id, database=database))[0], ConfirmedFact
        )
        await remove_fact(account_id, kept.id, database=database)


async def test_batches_in_opposite_orders_do_not_deadlock(
    database: Database, account_id: UUID
) -> None:
    batch = [proposal(value) for value in VALUES]

    await asyncio.gather(
        *(
            propose_facts(account_id, offered, database=database)
            for offered in [batch, batch[::-1]] * 8
        )
    )

    assert len(await stored(database, account_id)) == len(VALUES)


async def test_nothing_is_saved_for_an_account_that_does_not_exist(database: Database) -> None:
    gone = uuid4()

    for attempt in (
        save_user_fact(gone, NAME, database=database),
        propose_facts(gone, [proposal(NAME)], database=database),
        confirm_fact(gone, uuid4(), database=database),
        remove_fact(gone, uuid4(), database=database),
    ):
        with pytest.raises(AccountNotFoundError):
            await attempt
    assert await stored(database, gone) == ()


async def test_personal_data_stays_out_of_logs_and_errors(
    database: Database, account_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    for value in VALUES:
        proposed = await propose(database, account_id, value)
        await confirm_fact(account_id, proposed.id, database=database)
        await save_user_fact(account_id, value, database=database)
    facts = await stored(database, account_id)
    await find_missing_basics(account_id, database=database)

    assert "INSERT INTO profile_facts" in caplog.text
    for shown in (caplog.text, repr(facts), str(facts)):
        for secret in ("Secretsmith", "Secretville", "4155552671", "Secret quote"):
            assert secret not in shown


BASICS = Basics(full_name=NAME, residence=RESIDENCE, phone=PHONE, markets=MARKETS)


async def test_the_basics_are_saved_together_or_not_at_all(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = profile_facts.save_user_fact
    saved: list[str] = []

    async def fail_on_the_last(
        session: AsyncSession, account_id: UUID, value: FactValue
    ) -> ConfirmedFact:
        if len(saved) == 3:
            raise RuntimeError("stopped part of the way")
        saved.append(value.kind)
        return await save(session, account_id, value)

    monkeypatch.setattr(profile_facts, "save_user_fact", fail_on_the_last)
    with pytest.raises(RuntimeError):
        await save_basics(account_id, BASICS, database=database)

    assert await stored(database, account_id) == ()


async def test_saving_basics_keeps_the_quote_of_an_equal_proposal(
    database: Database, account_id: UUID
) -> None:
    await propose(database, account_id, NAME)

    await save_basics(account_id, BASICS, database=database)

    [name] = [fact for fact in await stored(database, account_id) if fact.value == NAME]
    assert (name.source, name.evidence) == ("resume", "Secret quote")
    assert name.confirmed_at
    assert not (await find_missing_basics(account_id, database=database)).missing


async def test_basics_for_a_deleted_account_are_refused(database: Database) -> None:
    with pytest.raises(AccountNotFoundError):
        await save_basics(uuid4(), BASICS, database=database)


@pytest.mark.parametrize("first", ["save", "proposal"])
async def test_a_save_and_a_resume_proposal_at_once_do_not_deadlock(
    database: Database, account_id: UUID, first: str
) -> None:
    async def both_waiting(count: int) -> bool:
        return await count_blocked_on_a_lock(database) == count

    proposals = [proposal(value) for value in VALUES]
    writers: dict[str, Callable[[], Coroutine[None, None, object]]] = {
        "save": lambda: save_basics(account_id, BASICS, database=database),
        "proposal": lambda: propose_facts(account_id, proposals, database=database),
    }
    second = next(name for name in writers if name != first)
    # Holding a fact from the middle of the order stops the first writer after its first rows.
    async with database.unit_of_work() as holder:
        await profile_facts.add_proposed_facts(holder, account_id, [proposal(PHONE)])
        started = [asyncio.create_task(writers[first]())]
        await eventually(lambda: both_waiting(1))
        started.append(asyncio.create_task(writers[second]()))
        await eventually(lambda: both_waiting(2))

    await asyncio.gather(*started)

    assert not (await find_missing_basics(account_id, database=database)).missing


def answer(market: Market, *, authorized: bool, needs_sponsorship: bool) -> WorkEligibility:
    return WorkEligibility.for_market(
        market, authorized=authorized, needs_sponsorship=needs_sponsorship
    )


def choose(*markets: Market) -> Markets:
    return Markets(markets=frozenset(markets))


async def missing(database: Database, account_id: UUID) -> tuple[Market, ...]:
    return (await find_missing_work_eligibility(account_id, database=database)).missing


async def confirmed_values(database: Database, account_id: UUID) -> list[FactValue]:
    return [fact.value for fact in await read_confirmed_facts(account_id, database=database)]


@pytest.mark.parametrize("answers", [(US_ANSWER,), (INDIA_ANSWER,), ANSWERS])
async def test_answers_are_saved_as_the_persons_confirmed_facts(
    database: Database, account_id: UUID, answers: tuple[WorkEligibility, ...]
) -> None:
    await save_work_eligibility(account_id, answers, database=database)

    facts = await read_confirmed_facts(account_id, database=database)
    assert {fact.value for fact in facts} == set(answers)
    assert [(fact.source, fact.evidence) for fact in facts] == [("user", None)] * len(answers)


async def test_a_changed_answer_replaces_only_its_own_market(
    database: Database, account_id: UUID
) -> None:
    await save_work_eligibility(account_id, ANSWERS, database=database)
    india, us = await read_confirmed_facts(account_id, database=database)
    changed = answer("us", authorized=False, needs_sponsorship=False)

    await save_work_eligibility(account_id, (changed, INDIA_ANSWER), database=database)

    kept, replaced = await read_confirmed_facts(account_id, database=database)
    assert kept == india
    assert replaced.value == changed
    assert replaced.id != us.id
    assert replaced.updated_at > us.updated_at


async def test_saving_the_same_answers_again_changes_nothing(
    database: Database, account_id: UUID
) -> None:
    await save_work_eligibility(account_id, ANSWERS, database=database)
    first = await stored(database, account_id)

    await save_work_eligibility(account_id, ANSWERS[::-1], database=database)

    assert await stored(database, account_id) == first


async def test_two_answers_for_one_market_save_nothing(
    database: Database, account_id: UUID
) -> None:
    other = answer("us", authorized=True, needs_sponsorship=False)

    with pytest.raises(RepeatedMarketError):
        await save_work_eligibility(account_id, (INDIA_ANSWER, US_ANSWER, other), database=database)

    assert await stored(database, account_id) == ()


async def test_the_answers_are_saved_together_or_not_at_all(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = profile_facts.save_user_fact
    saved: list[str] = []

    async def fail_on_the_last(
        session: AsyncSession, account_id: UUID, value: FactValue
    ) -> ConfirmedFact:
        if saved:
            raise RuntimeError("stopped part of the way")
        saved.append(value.kind)
        return await save(session, account_id, value)

    monkeypatch.setattr(profile_facts, "save_user_fact", fail_on_the_last)
    with pytest.raises(RuntimeError):
        await save_work_eligibility(account_id, ANSWERS, database=database)

    assert saved
    assert await stored(database, account_id) == ()


async def test_a_proposal_cannot_create_an_answer(database: Database, account_id: UUID) -> None:
    with pytest.raises(ValidationError):
        await propose_facts(
            account_id,
            [ProposedFact.model_validate({"value": US_ANSWER, "evidence": "Secret quote"})],
            database=database,
        )

    assert await stored(database, account_id) == ()


@pytest.mark.parametrize(
    ("markets", "answered", "unanswered"),
    [
        ((), (), ()),
        ((), ANSWERS, ()),
        (("us",), (), ("us",)),
        (("us",), (US_ANSWER,), ()),
        (("us",), (INDIA_ANSWER,), ("us",)),
        (("india",), (US_ANSWER,), ("india",)),
        (("us", "india"), (), ("india", "us")),
        (("us", "india"), (US_ANSWER,), ("india",)),
        (("us", "india"), ANSWERS, ()),
    ],
)
async def test_missing_answers_are_those_of_the_chosen_markets(
    database: Database,
    account_id: UUID,
    markets: tuple[Market, ...],
    answered: tuple[WorkEligibility, ...],
    unanswered: tuple[Market, ...],
) -> None:
    if markets:
        await save_user_fact(account_id, choose(*markets), database=database)
    await save_work_eligibility(account_id, answered, database=database)

    assert await missing(database, account_id) == unanswered


async def test_an_answer_for_a_market_no_longer_chosen_stays_and_is_not_reported(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, MARKETS, database=database)
    await save_work_eligibility(account_id, (US_ANSWER,), database=database)

    await save_user_fact(account_id, choose("india"), database=database)

    assert await missing(database, account_id) == ("india",)
    assert US_ANSWER in await confirmed_values(database, account_id)


async def test_markets_read_from_a_resume_ask_for_nothing_until_confirmed(
    database: Database, account_id: UUID
) -> None:
    proposed = await propose(database, account_id, MARKETS)
    assert await missing(database, account_id) == ()

    await confirm_fact(account_id, proposed.id, database=database)

    assert await missing(database, account_id) == ("india", "us")


async def test_another_accounts_markets_and_answers_do_not_count(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    await save_user_fact(other_id, MARKETS, database=database)
    await save_work_eligibility(other_id, ANSWERS, database=database)
    assert await missing(database, account_id) == ()

    await save_user_fact(account_id, choose("us"), database=database)

    assert await missing(database, account_id) == ("us",)
    assert await missing(database, other_id) == ()


@pytest.mark.parametrize("first", [0, 1])
async def test_two_saves_at_once_neither_deadlock_nor_mix_answers(
    database: Database, account_id: UUID, first: int
) -> None:
    async def both_waiting(count: int) -> bool:
        return await count_blocked_on_a_lock(database) == count

    orders: tuple[tuple[bool, tuple[Market, Market]], ...] = (
        (True, ("us", "india")),
        (False, ("india", "us")),
    )
    pairs = [
        tuple(answer(market, authorized=given, needs_sponsorship=given) for market in order)
        for given, order in orders
    ]
    # Holding the later of the two facts stops the first save with the earlier one written.
    async with database.unit_of_work() as holder:
        await profile_facts.save_user_fact(holder, account_id, US_ANSWER)
        started = [
            asyncio.create_task(save_work_eligibility(account_id, pairs[first], database=database))
        ]
        await eventually(lambda: both_waiting(1))
        started.append(
            asyncio.create_task(
                save_work_eligibility(account_id, pairs[1 - first], database=database)
            )
        )
        await eventually(lambda: both_waiting(2))

    await asyncio.gather(*started)

    assert set(await confirmed_values(database, account_id)) == set(pairs[1 - first])


@pytest.mark.parametrize("first", ["save", "proposal"])
async def test_answers_saved_next_to_a_resume_proposal_do_not_deadlock(
    database: Database, account_id: UUID, first: str
) -> None:
    async def proposing() -> None:
        await propose_facts(account_id, [proposal(value) for value in VALUES], database=database)

    async def saving() -> None:
        await save_work_eligibility(account_id, ANSWERS, database=database)

    writers = [saving, proposing] if first == "save" else [proposing, saving]
    for _ in range(10):
        await asyncio.gather(*(write() for write in writers))

    assert set(await confirmed_values(database, account_id)) == set(ANSWERS)
    assert len(await stored(database, account_id)) == len((*VALUES, *ANSWERS))


async def test_answers_stay_out_of_logs_and_reprs(
    database: Database, account_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    await save_work_eligibility(account_id, ANSWERS, database=database)
    facts = await stored(database, account_id)

    assert "INSERT INTO profile_facts" in caplog.text
    assert '"authorized"' not in caplog.text
    assert "'authorized'" not in caplog.text
    for shown in (repr(facts), str(facts)):
        assert "authorized" not in shown
        assert "needs_sponsorship" not in shown


async def to_ask(database: Database, account_id: UUID) -> tuple[Market, ...]:
    return (await find_work_eligibility_to_ask(account_id, database=database)).markets


async def skip(database: Database, account_id: UUID, *markets: Market) -> None:
    kinds: set[SkippableKind] = {work_eligibility_kind(market) for market in markets}
    await skip_questions(account_id, kinds, database=database)


@dataclass(frozen=True)
class Setup:
    chosen: tuple[Market, ...] = ("us", "india")
    answered: tuple[WorkEligibility, ...] = ()
    skipped: tuple[Market, ...] = ()
    asked: tuple[Market, ...] = ()
    unanswered: tuple[Market, ...] = ()


@pytest.mark.parametrize(
    "setup",
    [
        Setup(chosen=(), skipped=("us",)),
        Setup(asked=("india", "us"), unanswered=("india", "us")),
        Setup(skipped=("india",), asked=("us",), unanswered=("india", "us")),
        Setup(skipped=("us", "india"), unanswered=("india", "us")),
        Setup(answered=(US_ANSWER,), skipped=("india",), unanswered=("india",)),
        Setup(answered=(US_ANSWER,), skipped=("us",), asked=("india",), unanswered=("india",)),
        Setup(chosen=("us",), skipped=("india",), asked=("us",), unanswered=("us",)),
    ],
)
async def test_setup_asks_only_what_is_neither_answered_nor_skipped(
    database: Database, account_id: UUID, setup: Setup
) -> None:
    if setup.chosen:
        await save_user_fact(account_id, choose(*setup.chosen), database=database)
    await save_work_eligibility(account_id, setup.answered, database=database)
    facts = await stored(database, account_id)

    await skip(database, account_id, *setup.skipped)

    assert await to_ask(database, account_id) == setup.asked
    assert await missing(database, account_id) == setup.unanswered
    assert await stored(database, account_id) == facts


async def test_a_market_added_after_a_skip_is_asked_about_on_its_own(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, choose("india"), database=database)
    await skip(database, account_id, "india")

    await save_user_fact(account_id, MARKETS, database=database)

    assert await to_ask(database, account_id) == ("us",)


async def test_an_answer_wins_over_a_skip_and_the_skip_outlives_the_answer(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, choose("us"), database=database)
    await skip(database, account_id, "us")

    saved = await save_user_fact(account_id, US_ANSWER, database=database)

    assert US_ANSWER in await confirmed_values(database, account_id)
    assert await missing(database, account_id) == ()
    await remove_fact(account_id, saved.id, database=database)
    assert await to_ask(database, account_id) == ()
    assert await missing(database, account_id) == ("us",)


async def test_another_accounts_skips_do_not_count(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    for owner in (account_id, other_id):
        await save_user_fact(owner, MARKETS, database=database)

    await skip(database, other_id, "us", "india")

    assert await to_ask(database, account_id) == ("india", "us")
    assert await to_ask(database, other_id) == ()


async def test_nothing_is_skipped_for_a_deleted_account(database: Database) -> None:
    with pytest.raises(AccountNotFoundError):
        await skip(database, uuid4(), "us")


async def test_the_skips_are_saved_together_or_not_at_all(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    hurried = settings.model_copy(update={"db_statement_timeout_seconds": 0.5})
    skipper = Database(hurried, TEST_APPLICATION_NAME, pool_size=1, max_overflow=0)
    # India is given first and written first; a keys view is a set that keeps that order.
    given: tuple[SkippableKind, ...] = ("work_eligibility_india", "work_eligibility_us")
    try:
        async with database.unit_of_work() as holder:
            await skipped_questions.add_skipped_questions(
                holder, account_id, {"work_eligibility_us"}
            )
            with pytest.raises(exc.OperationalError):
                await skip_questions(account_id, dict.fromkeys(given).keys(), database=skipper)
    finally:
        await skipper.dispose()

    async with database.unit_of_work() as session:
        kept = await skipped_questions.list_skipped_questions(session, account_id)
    assert kept.kinds == {"work_eligibility_us"}


async def test_what_to_ask_is_read_from_one_state_of_the_database(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    await save_user_fact(account_id, choose("us"), database=database)
    read = profile_facts.list_confirmed_facts

    async def read_then_skip(
        session: AsyncSession, owner: UUID, *, kinds: Collection[str]
    ) -> tuple[ConfirmedFact, ...]:
        facts = await read(session, owner, kinds=kinds)
        async with database.unit_of_work() as other:
            await skipped_questions.add_skipped_questions(other, owner, {"work_eligibility_us"})
        return facts

    monkeypatch.setattr(profile_facts, "list_confirmed_facts", read_then_skip)
    seen = await to_ask(database, account_id)
    monkeypatch.undo()

    assert seen == ("us",)
    assert await to_ask(database, account_id) == ()


async def test_the_questions_say_what_is_chosen_answered_and_skipped(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, choose("us", "india"), database=database)
    await save_work_eligibility(account_id, (US_ANSWER,), database=database)
    await skip(database, account_id, "us", "india")

    questions = await read_work_eligibility_questions(account_id, database=database)

    assert questions.markets == ("india", "us")
    assert questions.answers == (US_ANSWER,)
    assert questions.skipped == {"india"}


async def test_answers_and_skips_of_one_save_are_written_together(
    database: Database, account_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(*_: object) -> None:
        raise RuntimeError("the skip could not be written")

    await save_user_fact(account_id, choose("us", "india"), database=database)

    with monkeypatch.context() as patched:
        patched.setattr(skipped_questions, "add_skipped_questions", failing)
        with pytest.raises(RuntimeError):
            await save_work_eligibility(
                account_id, (US_ANSWER,), skipped={"india"}, database=database
            )
    rolled_back = await missing(database, account_id)
    await save_work_eligibility(account_id, (US_ANSWER,), skipped={"india"}, database=database)

    assert rolled_back == ("india", "us")
    assert await missing(database, account_id) == ("india",)
    assert await to_ask(database, account_id) == ()


async def test_saved_preferences_are_read_back_and_replaced_by_the_next_save(
    database: Database, account_id: UUID
) -> None:
    assert await read_job_preferences(account_id, database=database) is None

    await save_job_preferences(account_id, PREFERENCES, database=database)
    first = await read_job_preferences(account_id, database=database)
    await save_job_preferences(account_id, OTHER_PREFERENCES, database=database)

    assert first == PREFERENCES
    assert await read_job_preferences(account_id, database=database) == OTHER_PREFERENCES
    assert await confirmed_values(database, account_id) == [OTHER_PREFERENCES]


async def test_what_setup_asks_is_read_without_the_work_history(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, choose("us"), database=database)
    await save_job_preferences(account_id, PREFERENCES, database=database)
    # A job that cannot be read shows whether it was loaded.
    await insert_row(database, account_id, Row("job", {"title": 7}))

    assert await read_job_preferences(account_id, database=database) == PREFERENCES
    assert not await should_ask_for_job_preferences(account_id, database=database)
    assert await missing(database, account_id) == ("us",)
    assert await to_ask(database, account_id) == ("us",)
    assert "markets" not in (await find_missing_basics(account_id, database=database)).missing
    with pytest.raises(UnreadableFactError):
        await read_confirmed_facts(account_id, database=database)


async def test_preferences_that_say_the_same_change_nothing(
    database: Database, account_id: UUID
) -> None:
    await save_job_preferences(account_id, PREFERENCES, database=database)
    first = await stored(database, account_id)
    respaced = PREFERENCES.model_dump() | {
        "roles": ["C++  Developer ", ".NET Engineer", "डेटा इंजीनियर", "c++ developer"],
        "levels": ["lead", "senior", "entry", "senior"],
    }

    await save_job_preferences(
        account_id, JobPreferences.model_validate(respaced), database=database
    )

    assert await stored(database, account_id) == first


async def test_roles_in_another_order_are_another_choice(
    database: Database, account_id: UUID
) -> None:
    await save_job_preferences(account_id, PREFERENCES, database=database)
    reordered = PREFERENCES.model_copy(update={"roles": PREFERENCES.roles[::-1]})

    await save_job_preferences(account_id, reordered, database=database)

    assert await read_job_preferences(account_id, database=database) == reordered


@pytest.mark.parametrize(
    ("steps", "asked", "kept"),
    [
        ((), True, None),
        (("skip",), False, None),
        (("save",), False, PREFERENCES),
        (("skip", "save"), False, PREFERENCES),
        (("save", "skip"), False, PREFERENCES),
    ],
)
async def test_preferences_are_asked_for_until_answered_or_skipped(
    database: Database,
    account_id: UUID,
    steps: tuple[str, ...],
    asked: bool,
    kept: JobPreferences | None,
) -> None:
    for step in steps:
        if step == "skip":
            await skip_questions(account_id, {"job_preferences"}, database=database)
        else:
            await save_job_preferences(account_id, PREFERENCES, database=database)

    assert await should_ask_for_job_preferences(account_id, database=database) is asked
    assert await read_job_preferences(account_id, database=database) == kept


async def test_skipping_preferences_leaves_the_other_questions_as_they_were(
    database: Database, account_id: UUID
) -> None:
    await save_user_fact(account_id, MARKETS, database=database)

    await skip_questions(account_id, {"job_preferences"}, database=database)

    assert await to_ask(database, account_id) == ("india", "us")


async def test_one_account_never_sees_or_changes_anothers_preferences(
    database: Database, account_id: UUID, other_id: UUID
) -> None:
    await save_job_preferences(account_id, PREFERENCES, database=database)

    assert await read_job_preferences(other_id, database=database) is None
    assert await should_ask_for_job_preferences(other_id, database=database)
    await save_job_preferences(other_id, OTHER_PREFERENCES, database=database)
    await skip_questions(other_id, {"job_preferences"}, database=database)

    assert await read_job_preferences(account_id, database=database) == PREFERENCES
    assert await read_job_preferences(other_id, database=database) == OTHER_PREFERENCES


async def test_preferences_are_not_saved_for_a_deleted_account(database: Database) -> None:
    with pytest.raises(AccountNotFoundError):
        await save_job_preferences(uuid4(), PREFERENCES, database=database)


async def test_preferences_stay_out_of_the_logs(
    database: Database, account_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="sqlalchemy.engine")

    await save_job_preferences(account_id, PREFERENCES, database=database)

    assert "INSERT INTO profile_facts" in caplog.text
    assert "Secret" not in caplog.text


@pytest.mark.parametrize(
    "change",
    [
        lambda account_id, database: save_user_fact(account_id, NAME, database=database),
        lambda account_id, database: save_basics(
            account_id,
            Basics(full_name=NAME, residence=RESIDENCE, phone=PHONE, markets=MARKETS),
            database=database,
        ),
        lambda account_id, database: save_work_eligibility(account_id, ANSWERS, database=database),
        lambda account_id, database: save_job_preferences(
            account_id, PREFERENCES, database=database
        ),
        lambda account_id, database: skip_questions(
            account_id, {JOB_PREFERENCES_KIND}, database=database
        ),
        lambda account_id, database: skip_resume_unless_stored(account_id, database=database),
    ],
    ids=["one fact", "basics", "work permission", "jobs wanted", "skipped", "resume skipped"],
)
async def test_every_change_is_told_to_open_pages(
    database: Database,
    account_id: UUID,
    change: Callable[[UUID, Database], Coroutine[object, object, object]],
) -> None:
    await change(account_id, database)

    async with database.unit_of_work() as session:
        assert list(await session.scalars(select(EventRecord.kind))) == ["profile_changed"]
