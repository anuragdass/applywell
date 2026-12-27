from collections.abc import Sequence
from datetime import UTC, date, datetime
from itertools import combinations_with_replacement, islice, permutations, product
from uuid import UUID, uuid4

import pytest

from applywell.db.connection import Database
from applywell.schemas.career import Job, Skill
from applywell.schemas.profile import ConfirmedFact, FactValue, ProposedFact
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.time_worked import TimeWorked, UncountedJob, UncountedReason
from applywell.services.profile import save_user_fact
from applywell.services.time_worked import read_time_worked, time_worked
from tests.conftest import add_account
from tests.proposed_facts import propose_facts

TODAY = date(2021, 8, 15)
MOMENT = datetime(2021, 1, 1, tzinfo=UTC)


def written(text: str) -> PartialDate:
    year, _, month = text.partition("-")
    return PartialDate(year=int(year), month=int(month) if month else None)


def job(start: str | None, end: str | None = None) -> Job:
    return Job(
        employer="Orchard Works",
        start=None if start is None else written(start),
        end=None if end in (None, "now") else written(end),
        current=end == "now",
    )


def confirmed(value: FactValue) -> ConfirmedFact:
    return ConfirmedFact(
        id=uuid4(),
        value=value,
        source="user",
        evidence=None,
        doubts=(),
        confirmed_at=MOMENT,
        created_at=MOMENT,
        updated_at=MOMENT,
    )


def bounds(*jobs: Job, today: date = TODAY) -> tuple[int, int]:
    result = time_worked([confirmed(value) for value in jobs], today)
    return result.fewest_months, result.most_months


@pytest.mark.parametrize(
    ("jobs", "expected"),
    [
        ([job("2020-01", "2020-03")], (3, 3)),
        ([job("2020-05", "2020-05")], (1, 1)),
        ([job("2020-01", "2020-06"), job("2020-04", "2020-09")], (9, 9)),
        ([job("2019-01", "2019-12"), job("2019-03", "2019-04")], (12, 12)),
        ([job("2019-01", "2019-02"), job("2020-01", "2020-02")], (4, 4)),
        ([job("2021-06", "now")], (3, 3)),
        ([job("2021-08", "now")], (1, 1)),
        ([job("2021-07", "2025-01")], (2, 2)),
        ([job("2020", "2020")], (1, 12)),
        ([job("2021", "2021")], (1, 8)),
        ([job("2021", "now")], (1, 8)),
        ([job("2020", "2022")], (9, 20)),
        ([job("2018", "2020")], (14, 36)),
        ([job("2020", "now")], (9, 20)),
        ([job("2020-03", "2020")], (1, 10)),
        ([job("2020", "2020-03")], (1, 3)),
        ([job("2020", "2020"), job("2020", "2020")], (1, 12)),
        ([job("2019", "2019"), job("2020", "2020")], (2, 24)),
        ([job("2020-01", "2020-02"), job("2020", "2020")], (2, 12)),
        ([job("2020", "2020"), job("2020-02", "2020-02"), job("2020-09", "2020-09")], (2, 12)),
        ([job("1950", "1950")], (1, 12)),
        ([job("1950-01", "now")], (860, 860)),
    ],
)
def test_bounds(jobs: list[Job], expected: tuple[int, int]) -> None:
    assert bounds(*jobs) == expected


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (job(None, "2020-01"), UncountedReason.NO_START_DATE),
        (job(None), UncountedReason.NO_START_DATE),
        (job(None, "now"), UncountedReason.NO_START_DATE),
        (job("2020-01"), UncountedReason.NO_END_DATE),
        (job("2021-09", "now"), UncountedReason.STARTS_IN_FUTURE),
        (job("2022", "now"), UncountedReason.STARTS_IN_FUTURE),
        (job("2022-01", "2023-01"), UncountedReason.STARTS_IN_FUTURE),
        (job("2022"), UncountedReason.STARTS_IN_FUTURE),
    ],
)
def test_a_job_that_cannot_be_counted_is_named(value: Job, reason: UncountedReason) -> None:
    fact = confirmed(value)

    assert time_worked([fact], TODAY) == TimeWorked(
        fewest_months=0,
        most_months=0,
        counted=frozenset(),
        uncounted=frozenset({UncountedJob(fact_id=fact.id, reason=reason)}),
    )


def test_without_any_job_nothing_is_missing() -> None:
    assert time_worked([confirmed(Skill(name="Pruning"))], TODAY) == TimeWorked(
        fewest_months=0, most_months=0, counted=frozenset(), uncounted=frozenset()
    )


def test_an_uncounted_job_stands_beside_the_counted_ones() -> None:
    counted = confirmed(job("2020-01", "2020-02"))
    missing = confirmed(job("2019-01"))

    result = time_worked([counted, missing], TODAY)

    assert (result.fewest_months, result.most_months) == (2, 2)
    assert result.counted == {counted.id}
    assert {uncounted.fact_id for uncounted in result.uncounted} == {missing.id}


def test_order_and_repetition_change_nothing() -> None:
    facts = [
        confirmed(value)
        for value in (job("2019", "2020"), job("2020-03", "now"), job("2020", "2020"), job(None))
    ]
    expected = time_worked(facts, TODAY)

    for ordering in permutations(facts):
        assert time_worked(ordering, TODAY) == expected
    assert time_worked(facts * 3, TODAY) == expected
    twice = time_worked([*facts, *(confirmed(fact.value) for fact in facts)], TODAY)
    assert (twice.fewest_months, twice.most_months) == (
        expected.fewest_months,
        expected.most_months,
    )


def test_a_hundred_jobs() -> None:
    assert bounds(*[job(str(1950 + number % 70), "now") for number in range(100)]) == (
        849,
        860,
    )
    one_year_each = [str(1950 + number % 50) for number in range(100)]
    assert bounds(*[job(year, year) for year in one_year_each]) == (50, 600)


def _number(year: int, month: int) -> int:
    return year * 12 + month - 1


FIRST_MONTH = _number(2019, 1)


def _possible(day: PartialDate) -> list[int]:
    months = range(1, 13) if day.month is None else [day.month]
    return [_number(day.year, month) for month in months]


def _every_reading(value: Job, today: date) -> set[int]:
    """Each set of months the job can have been, as a bit mask that begins at the first date."""
    assert value.start is not None
    now = _number(today.year, today.month)
    ends = [now] if value.end is None else _possible(value.end)
    return {
        (1 << (min(last, now) + 1 - FIRST_MONTH)) - (1 << (first - FIRST_MONTH))
        for first, last in product(_possible(value.start), ends)
        if first <= now and first <= last
    }


def _brute_force(jobs: Sequence[Job], today: date) -> tuple[int, int]:
    unions = {0}
    for value in jobs:
        readings = _every_reading(value, today)
        unions = {union | reading for union in unions for reading in readings}
    sizes = [union.bit_count() for union in unions]
    return min(sizes), max(sizes)


DATES = ("2019", "2019-11", "2020", "2020-01", "2020-06", "2020-12", "2021", "2021-03", "2021-08")


def _can_be_counted(start: str, end: str) -> bool:
    if end == "now":
        return True
    return not written(start).is_later_than(written(end))


SHAPES = [
    job(start, end)
    for start, end in product(DATES, (*DATES, "now", "2022"))
    if _can_be_counted(start, end)
]


def test_every_pair_of_jobs_agrees_with_every_possible_reading() -> None:
    for pair in product(SHAPES, repeat=2):
        assert bounds(*pair) == _brute_force(pair, TODAY), pair


# Mostly dates without a month, which is where the bounds are not plain.
OPEN_SHAPES = [
    job("2019", "2019"),
    job("2019", "2020"),
    job("2020", "2020"),
    job("2020", "2021"),
    job("2021", "now"),
    job("2019-11", "2020"),
    job("2020", "2020-06"),
    job("2020-06", "2020-06"),
    job("2020-12", "2021-03"),
]


# All the triples; of the longer sets, which grow costly to enumerate, every so many.
@pytest.mark.parametrize(("count", "every"), [(3, 1), (4, 9), (5, 25)])
def test_several_jobs_agree_with_every_possible_reading(count: int, every: int) -> None:
    for jobs in islice(combinations_with_replacement(OPEN_SHAPES, count), 0, None, every):
        assert bounds(*jobs) == _brute_force(jobs, TODAY), jobs


async def test_only_the_accounts_own_confirmed_jobs_count(
    database: Database, account_id: UUID
) -> None:
    other_id = await add_account(database, "other@example.com")
    own = await save_user_fact(account_id, job("2020-01", "2020-03"), database=database)
    await save_user_fact(other_id, job("2018-01", "2018-12"), database=database)
    unconfirmed = ProposedFact(value=job("2015-01", "2015-12"), evidence="Orchard Works")
    await propose_facts(account_id, [unconfirmed], database=database)

    result = await read_time_worked(account_id, today=TODAY, database=database)

    assert result == TimeWorked(
        fewest_months=3, most_months=3, counted=frozenset({own.id}), uncounted=frozenset()
    )
