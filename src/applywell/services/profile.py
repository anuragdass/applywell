from collections.abc import Collection, Hashable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import profile_facts, skipped_questions
from applywell.db.accounts import require_account
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.schemas.career import CareerKind, CareerValue, Education, Job
from applywell.schemas.events import ProfileChanged
from applywell.schemas.page_copy import UNREADABLE_WORD
from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
    SETUP_KINDS,
    BasicFact,
    Basics,
    ConfirmedFact,
    Fact,
    FactValue,
    JobPreferences,
    Market,
    Markets,
    MissingBasics,
    MissingWorkEligibility,
    SkippableKind,
    WorkEligibility,
    WorkEligibilityQuestions,
    WorkEligibilityToAsk,
    work_eligibility_kind,
)
from applywell.services.fact_repeats import (
    is_known_by_name,
    repeat_key,
    values_to_remember,
)

# Far more than a person has to state, and few enough for the page that lists them all.
CAREER_FACTS_MAX: Final[Mapping[CareerKind, int]] = {
    "job": 50,
    "education": 30,
    "skill": 300,
    "certification": 100,
    "language": 30,
    "achievement": 100,
    "link": 30,
}


class RepeatedFactError(Exception):
    def __init__(self, existing_id: UUID) -> None:
        super().__init__("the profile already has this")
        self.existing_id = existing_id


class UnreadableWordError(Exception):
    """An application would say it as it stands, so the person has to put the word in first."""

    def __init__(self) -> None:
        super().__init__("a word of the fact could not be read and is still missing")


class ProfileFullError(Exception):
    def __init__(self, kind: str, at_most: int, held: int) -> None:
        super().__init__("the profile holds no more of this kind")
        self.kind = kind
        self.at_most = at_most
        self.held = held


class RepeatedMarketError(Exception):
    def __init__(self) -> None:
        super().__init__("there is more than one answer for a market")


async def read_facts_including_unconfirmed(
    account_id: UUID, *, database: Database
) -> tuple[Fact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.list_facts_including_unconfirmed(session, account_id)


async def read_confirmed_facts(
    account_id: UUID, *, kinds: Collection[str] | None = None, database: Database
) -> tuple[ConfirmedFact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.list_confirmed_facts(session, account_id, kinds=kinds)


async def save_user_fact(
    account_id: UUID, value: FactValue, *, database: Database
) -> ConfirmedFact:
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        saved = await profile_facts.save_user_fact(session, account_id, value)
        await _refuse_repeat(session, account_id, saved)
        await publish_event(session, account_id, ProfileChanged())
    return saved


async def read_newest_fact_id(
    account_id: UUID, kind: CareerKind, *, database: Database
) -> UUID | None:
    async with database.unit_of_work() as session:
        return await profile_facts.find_newest_fact_id(session, account_id, kind)


async def _held_facts(
    session: AsyncSession, account_id: UUID, kind: str, wanted: Mapping[Hashable, CareerValue]
) -> tuple[dict[Hashable, Fact], int]:
    """What is held of what is wanted, by repeat key, and how many of the kind are held in all."""
    # Jobs and courses can hold far too much text to read all of them for one comparison.
    long = {key: value for key, value in wanted.items() if isinstance(value, Job | Education)}
    if not long:
        facts = await profile_facts.list_facts_including_unconfirmed(session, account_id, kind=kind)
        return {repeat_key(fact.value): fact for fact in facts}, len(facts)
    held: dict[Hashable, Fact] = {}
    for key, value in long.items():
        if fact := await profile_facts.find_equal_fact(session, account_id, value):
            held[key] = fact
    return held, await profile_facts.count_facts_of_kind(session, account_id, kind)


@dataclass(frozen=True)
class Addition:
    """What became of the entries of one form, each in the order typed."""

    added: tuple[Fact, ...]
    already_there: tuple[Fact, ...]


async def add_facts(
    account_id: UUID,
    values: Sequence[CareerValue],
    *,
    since: UUID | None,
    database: Database,
) -> Addition:
    """Adds, all or none, those that the profile does not have yet. All are of one kind.

    `since` is the newest fact of the kind there was when the form was opened. The same value
    stated by the person after it was stored by this form, sent before, and so counts as added.
    """
    wanted = _each_once(values)
    kind = values[0].kind
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        held, count = await _held_facts(session, account_id, kind, wanted)
        new = [value for key, value in wanted.items() if key not in held]
        stored: tuple[ConfirmedFact, ...] = ()
        if new:
            require_room(kind, count, len(new))
            stored = await profile_facts.add_user_facts(session, account_id, new)
            await publish_event(session, account_id, ProfileChanged())
            held |= {repeat_key(fact.value): fact for fact in stored}
    stored_now = {fact.id for fact in stored}
    added: list[Fact] = []
    already_there: list[Fact] = []
    for key, value in wanted.items():
        fact = held[key]
        by_this_form = fact.id in stored_now or (
            fact.source == "user" and fact.value == value and (since is None or fact.id > since)
        )
        (added if by_this_form else already_there).append(fact)
    return Addition(tuple(added), tuple(already_there))


async def save_basics(account_id: UUID, basics: Basics, *, database: Database) -> None:
    values = (basics.full_name, basics.residence, basics.phone, basics.markets)
    async with database.unit_of_work() as session:
        await profile_facts.save_user_facts(session, account_id, values)
        await publish_event(session, account_id, ProfileChanged())


async def save_work_eligibility(
    account_id: UUID,
    answers: Sequence[WorkEligibility],
    *,
    skipped: AbstractSet[Market] = frozenset(),
    database: Database,
) -> None:
    if len({answer.kind for answer in answers}) < len(answers):
        raise RepeatedMarketError
    async with database.unit_of_work() as session:
        await profile_facts.save_user_facts(session, account_id, answers)
        await skipped_questions.add_skipped_questions(
            session, account_id, {work_eligibility_kind(market) for market in skipped}
        )
        await publish_event(session, account_id, ProfileChanged())


async def save_job_preferences(
    account_id: UUID, preferences: JobPreferences, *, database: Database
) -> None:
    async with database.unit_of_work() as session:
        await profile_facts.save_user_fact(session, account_id, preferences)
        await publish_event(session, account_id, ProfileChanged())


async def read_job_preferences(account_id: UUID, *, database: Database) -> JobPreferences | None:
    confirmed = await read_confirmed_facts(account_id, kinds=SETUP_KINDS, database=database)
    return saved_job_preferences(confirmed)


async def should_ask_for_job_preferences(account_id: UUID, *, database: Database) -> bool:
    async with database.consistent_reads() as session:
        confirmed = await profile_facts.list_confirmed_facts(session, account_id, kinds=SETUP_KINDS)
        skipped = await skipped_questions.list_skipped_questions(session, account_id)
    return saved_job_preferences(confirmed) is None and JOB_PREFERENCES_KIND not in skipped.kinds


async def confirm_fact(
    account_id: UUID,
    fact_id: UUID,
    *,
    correction: FactValue | None = None,
    database: Database,
) -> ConfirmedFact:
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        confirmed = await profile_facts.confirm_fact(
            session, account_id, fact_id, correction, kept_of=values_to_remember
        )
        if UNREADABLE_WORD in confirmed.value.model_dump_json():
            raise UnreadableWordError
        await _refuse_repeat(session, account_id, confirmed)
        await publish_event(session, account_id, ProfileChanged())
    return confirmed


async def remove_fact(account_id: UUID, fact_id: UUID, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await profile_facts.delete_fact(session, account_id, fact_id)
        await publish_event(session, account_id, ProfileChanged())


async def find_missing_basics(account_id: UUID, *, database: Database) -> MissingBasics:
    confirmed = await read_confirmed_facts(account_id, kinds=SETUP_KINDS, database=database)
    known = {fact.value.kind for fact in confirmed}
    return MissingBasics(missing=tuple(basic for basic in BasicFact if basic not in known))


async def skip_questions(
    account_id: UUID, kinds: AbstractSet[SkippableKind], *, database: Database
) -> None:
    async with database.unit_of_work() as session:
        await skipped_questions.add_skipped_questions(session, account_id, kinds)
        await publish_event(session, account_id, ProfileChanged())


async def find_missing_work_eligibility(
    account_id: UUID, *, database: Database
) -> MissingWorkEligibility:
    confirmed = await read_confirmed_facts(account_id, kinds=SETUP_KINDS, database=database)
    return MissingWorkEligibility(missing=_unanswered_markets(confirmed))


async def read_work_eligibility_questions(
    account_id: UUID, *, database: Database
) -> WorkEligibilityQuestions:
    async with database.consistent_reads() as session:
        confirmed = await profile_facts.list_confirmed_facts(session, account_id, kinds=SETUP_KINDS)
        skipped = await skipped_questions.list_skipped_questions(session, account_id)
    return WorkEligibilityQuestions(
        markets=chosen_markets(confirmed),
        answers=tuple(fact.value for fact in confirmed if isinstance(fact.value, WorkEligibility)),
        skipped=frozenset(
            market
            for market in _unanswered_markets(confirmed)
            if work_eligibility_kind(market) in skipped.kinds
        ),
    )


async def find_work_eligibility_to_ask(
    account_id: UUID, *, database: Database
) -> WorkEligibilityToAsk:
    questions = await read_work_eligibility_questions(account_id, database=database)
    return WorkEligibilityToAsk(
        markets=tuple(
            market
            for market in questions.markets
            if questions.answer_for(market) is None and market not in questions.skipped
        )
    )


async def _refuse_repeat(session: AsyncSession, account_id: UUID, written: ConfirmedFact) -> None:
    """Raised inside the unit of work that wrote the fact, which takes the write back."""
    if not is_known_by_name(written.value):
        return
    key = repeat_key(written.value)
    for other in await profile_facts.list_facts_including_unconfirmed(session, account_id):
        if other.id != written.id and repeat_key(other.value) == key:
            raise RepeatedFactError(other.id)


def _each_once(values: Sequence[CareerValue]) -> dict[Hashable, CareerValue]:
    """The first spelling of each."""
    once: dict[Hashable, CareerValue] = {}
    for value in values:
        once.setdefault(repeat_key(value), value)
    return once


def require_room(kind: CareerKind, held: int, new: int) -> None:
    at_most = CAREER_FACTS_MAX[kind]
    if held + new > at_most:
        raise ProfileFullError(kind, at_most, held)


def saved_job_preferences(confirmed: Sequence[ConfirmedFact]) -> JobPreferences | None:
    return next((fact.value for fact in confirmed if isinstance(fact.value, JobPreferences)), None)


def chosen_markets(confirmed: Sequence[ConfirmedFact]) -> tuple[Market, ...]:
    return tuple(
        sorted(
            market
            for fact in confirmed
            if isinstance(fact.value, Markets)
            for market in fact.value.markets
        )
    )


def _unanswered_markets(confirmed: Sequence[ConfirmedFact]) -> tuple[Market, ...]:
    known = {fact.value.kind for fact in confirmed}
    return tuple(
        market for market in chosen_markets(confirmed) if work_eligibility_kind(market) not in known
    )
