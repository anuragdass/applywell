from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from uuid import UUID

from applywell.db import profile_facts, skipped_questions
from applywell.db.connection import Database
from applywell.schemas.profile import (
    JOB_PREFERENCES_KIND,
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
    ProposedFact,
    SkippableKind,
    WorkEligibility,
    WorkEligibilityQuestions,
    WorkEligibilityToAsk,
    work_eligibility_kind,
)


class RepeatedMarketError(Exception):
    def __init__(self) -> None:
        super().__init__("there is more than one answer for a market")


async def read_facts_including_unconfirmed(
    account_id: UUID, *, database: Database
) -> tuple[Fact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.list_facts_including_unconfirmed(session, account_id)


async def read_confirmed_facts(
    account_id: UUID, *, database: Database
) -> tuple[ConfirmedFact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.list_confirmed_facts(session, account_id)


async def save_user_fact(
    account_id: UUID, value: FactValue, *, database: Database
) -> ConfirmedFact:
    async with database.unit_of_work() as session:
        return await profile_facts.save_user_fact(session, account_id, value)


async def save_basics(account_id: UUID, basics: Basics, *, database: Database) -> None:
    values = (basics.full_name, basics.residence, basics.phone, basics.markets)
    async with database.unit_of_work() as session:
        await profile_facts.save_user_facts(session, account_id, values)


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


async def save_job_preferences(
    account_id: UUID, preferences: JobPreferences, *, database: Database
) -> None:
    async with database.unit_of_work() as session:
        await profile_facts.save_user_fact(session, account_id, preferences)


async def read_job_preferences(account_id: UUID, *, database: Database) -> JobPreferences | None:
    confirmed = await read_confirmed_facts(account_id, database=database)
    return _job_preferences(confirmed)


async def should_ask_for_job_preferences(account_id: UUID, *, database: Database) -> bool:
    async with database.consistent_reads() as session:
        confirmed = await profile_facts.list_confirmed_facts(session, account_id)
        skipped = await skipped_questions.list_skipped_questions(session, account_id)
    return _job_preferences(confirmed) is None and JOB_PREFERENCES_KIND not in skipped.kinds


async def propose_resume_facts(
    account_id: UUID, proposals: Sequence[ProposedFact], *, database: Database
) -> tuple[Fact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.add_proposed_facts(session, account_id, proposals)


async def confirm_fact(
    account_id: UUID,
    fact_id: UUID,
    *,
    correction: FactValue | None = None,
    database: Database,
) -> ConfirmedFact:
    async with database.unit_of_work() as session:
        return await profile_facts.confirm_fact(session, account_id, fact_id, correction)


async def remove_fact(account_id: UUID, fact_id: UUID, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await profile_facts.delete_fact(session, account_id, fact_id)


async def find_missing_basics(account_id: UUID, *, database: Database) -> MissingBasics:
    confirmed = await read_confirmed_facts(account_id, database=database)
    known = {fact.value.kind for fact in confirmed}
    return MissingBasics(missing=tuple(basic for basic in BasicFact if basic not in known))


async def skip_questions(
    account_id: UUID, kinds: AbstractSet[SkippableKind], *, database: Database
) -> None:
    async with database.unit_of_work() as session:
        await skipped_questions.add_skipped_questions(session, account_id, kinds)


async def find_missing_work_eligibility(
    account_id: UUID, *, database: Database
) -> MissingWorkEligibility:
    confirmed = await read_confirmed_facts(account_id, database=database)
    return MissingWorkEligibility(missing=_unanswered_markets(confirmed))


async def read_work_eligibility_questions(
    account_id: UUID, *, database: Database
) -> WorkEligibilityQuestions:
    async with database.consistent_reads() as session:
        confirmed = await profile_facts.list_confirmed_facts(session, account_id)
        skipped = await skipped_questions.list_skipped_questions(session, account_id)
    return WorkEligibilityQuestions(
        markets=_chosen_markets(confirmed),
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


def _job_preferences(confirmed: Sequence[ConfirmedFact]) -> JobPreferences | None:
    return next((fact.value for fact in confirmed if isinstance(fact.value, JobPreferences)), None)


def _chosen_markets(confirmed: Sequence[ConfirmedFact]) -> tuple[Market, ...]:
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
        market
        for market in _chosen_markets(confirmed)
        if work_eligibility_kind(market) not in known
    )
