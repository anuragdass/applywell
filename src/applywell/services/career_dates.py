"""The order and the dates of a person's work and study."""

import calendar
from collections.abc import Iterable

from applywell.schemas.career import Education, Job
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import PartialDate


def month_and_year(date: PartialDate) -> str:
    return f"{calendar.month_abbr[date.month]} {date.year}" if date.month else str(date.year)


def latest_first[FactT: Fact](facts: Iterable[FactT]) -> tuple[FactT, ...]:
    """Current first, then by end and start. What has no date keeps its place at the end."""
    return tuple(sorted(facts, key=_recency))


def _recency(fact: Fact) -> tuple[int, int, int]:
    value = fact.value
    if not isinstance(value, Job | Education):
        return (0, 0, 0)
    current = isinstance(value, Job) and value.current
    ended = value.end or value.start
    if not (current or ended):
        return (2, 0, 0)
    if current:
        return (0, 0, -_ordinal(value.start))
    return (1, -_ordinal(ended), -_ordinal(value.start))


def _ordinal(date: PartialDate | None) -> int:
    return date.year * 100 + (date.month or 0) if date else 0
