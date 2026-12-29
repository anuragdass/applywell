"""How long a person has worked, by the dates of the jobs they confirmed.

A month is a number counted from year zero, so that months can be held in ranges.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from applywell.db.connection import Database
from applywell.schemas.career import Job
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.resume_facts import PartialDate
from applywell.schemas.time_worked import TimeWorked, UncountedJob, UncountedReason
from applywell.services.profile import read_confirmed_facts

MONTHS_IN_YEAR = 12


@dataclass(frozen=True)
class _Period:
    """The months a job may have started in and those it may have ended in."""

    starts: range
    ends: range


async def read_time_worked(account_id: UUID, *, today: date, database: Database) -> TimeWorked:
    confirmed = await read_confirmed_facts(account_id, kinds=("job",), database=database)
    return time_worked(confirmed, today)


def time_worked(facts: Iterable[ConfirmedFact], today: date) -> TimeWorked:
    this_month = _month_number(today.year, today.month)
    periods: list[_Period] = []
    counted: set[UUID] = set()
    uncounted: set[UncountedJob] = set()
    for fact in facts:
        if not isinstance(fact.value, Job):
            continue
        period = _period(fact.value, this_month)
        if isinstance(period, UncountedReason):
            uncounted.add(UncountedJob(fact_id=fact.id, reason=period))
        else:
            counted.add(fact.id)
            periods.append(period)
    return TimeWorked(
        fewest_months=_fewest_months(periods),
        most_months=_most_months(periods),
        counted=frozenset(counted),
        uncounted=frozenset(uncounted),
    )


def most_years_if_certain(worked: TimeWorked) -> float | None:
    """None where the person may have worked any time: no job to count, or one without dates."""
    if worked.uncounted or not worked.counted:
        return None
    return worked.most_months / MONTHS_IN_YEAR


def full_years_if_certain(worked: TimeWorked) -> int | None:
    """None where the dates leave the full years open, as without a month."""
    years = worked.fewest_months // MONTHS_IN_YEAR
    is_open = worked.uncounted or years != worked.most_months // MONTHS_IN_YEAR
    return None if is_open else years


def _period(job: Job, this_month: int) -> _Period | UncountedReason:
    if job.start is None:
        return UncountedReason.NO_START_DATE
    starts = _months_of(job.start)
    if starts[0] > this_month:
        return UncountedReason.STARTS_IN_FUTURE
    if job.current:
        ends = range(this_month, this_month + 1)
    elif job.end is not None:
        written = _months_of(job.end)
        ends = range(min(written[0], this_month), min(written[-1], this_month) + 1)
    else:
        return UncountedReason.NO_END_DATE
    # A job cannot end before it starts, which narrows both where the dates share a year.
    return _Period(
        starts=range(starts[0], min(starts[-1], ends[-1]) + 1),
        ends=range(max(ends[0], starts[0]), ends[-1] + 1),
    )


def _months_of(written: PartialDate) -> range:
    if written.month is None:
        first = _month_number(written.year, 1)
        return range(first, first + MONTHS_IN_YEAR)
    month = _month_number(written.year, written.month)
    return range(month, month + 1)


def _month_number(year: int, month: int) -> int:
    return year * MONTHS_IN_YEAR + month - 1


def _fewest_months(periods: Sequence[_Period]) -> int:
    worked: set[int] = set()
    # Start and end in one year with no month given, so two windows are the same or apart.
    windows: list[range] = []
    for period in periods:
        latest_start, earliest_end = period.starts[-1], period.ends[0]
        if latest_start <= earliest_end:
            worked.update(range(latest_start, earliest_end + 1))
        else:
            windows.append(range(earliest_end, latest_start + 1))
    for window in windows:
        if worked.isdisjoint(window):
            worked.add(window[0])
    return len(worked)


def _most_months(periods: Sequence[_Period]) -> int:
    worked: set[int] = set()
    for period in periods:
        worked.update(range(period.starts[0], period.ends[-1] + 1))
    return len(worked)
