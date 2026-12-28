"""What the page about the applications so far shows. A split appears only once it can say
something: from a few applications on, and with at least two groups."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Final

from applywell import PRODUCT_NAME
from applywell.schemas.insights import SHOWN_BY_PROFILE, AppliedBy, Insights, ShownByProfile
from applywell.schemas.jobs import Platform
from applywell.schemas.profile import MARKETS, Market
from applywell.web.basics_form import MARKET_NAMES
from applywell.web.hidden_characters import clean_text
from applywell.web.sending_view import STOPS

ENOUGH_APPLICATIONS: Final = 5
_WEEK: Final = timedelta(weeks=1)
_PLATFORMS: Final[Mapping[Platform, str]] = {
    "greenhouse": "Greenhouse",
    "ashby": "Ashby",
    "lever": "Lever",
    "workday": "Workday",
}
_APPLIED_BY: Final[Mapping[AppliedBy, str]] = {
    "approved": "You approved it",
    "autopilot": "Autopilot sent it",
    "by_hand": "You applied yourself",
}
_SHOWN_BY_PROFILE: Final[Mapping[ShownByProfile, str]] = {
    "everything": "Everything required",
    "all_but_one": "All but one requirement",
    "less": "Less than that",
    "unknown": "Not known",
}


@dataclass(frozen=True)
class Row:
    label: str
    count: int
    percent: int
    """Of the longest bar."""


@dataclass(frozen=True)
class Split:
    name: str
    heading: str
    lead: str
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class InsightsPage:
    applied: int
    not_sent: tuple[tuple[int, str], ...]
    unconfirmed: int
    splits: tuple[Split, ...]
    skills: Split | None = field(repr=False)

    @property
    def is_empty(self) -> bool:
        return not (self.applied or self.not_sent or self.unconfirmed)

    @property
    def too_few(self) -> bool:
        return self.applied < ENOUGH_APPLICATIONS


def insights_page(insights: Insights, today: date) -> InsightsPage:
    stops = sorted(insights.stops.items(), key=lambda one: -one[1])
    enough = insights.applied >= ENOUGH_APPLICATIONS
    return InsightsPage(
        applied=insights.applied,
        not_sent=tuple((count, STOPS[reason]) for reason, count in stops),
        unconfirmed=insights.unconfirmed,
        splits=_splits(insights, today) if enough else (),
        skills=_skills(insights),
    )


def _splits(insights: Insights, today: date) -> tuple[Split, ...]:
    weeks = ((_week_words(monday, today), count) for monday, count in insights.weeks.items())
    shown = (
        (_SHOWN_BY_PROFILE[it], insights.shown_by_profile.get(it, 0)) for it in SHOWN_BY_PROFILE
    )
    splits = (
        Split("weeks", "Week by week", "How many jobs you applied to.", _rows(weeks)),
        Split(
            "fit",
            "What your profile shows",
            "How much of what these jobs require is in your profile as it is now.",
            _rows(one for one in shown if one[1]),
        ),
        Split(
            "markets",
            "Country",
            "Where these jobs can be done.",
            _most_first((_market_words(it), count) for it, count in insights.markets.items()),
        ),
        Split(
            "applied-by",
            "Who sent them",
            f"{PRODUCT_NAME} sends what you approved, or what autopilot chose.",
            _most_first((_APPLIED_BY[it], count) for it, count in insights.applied_by.items()),
        ),
        Split(
            "platforms",
            "Application site",
            "The service the employer uses for its form.",
            _most_first((_PLATFORMS[it], count) for it, count in insights.platforms.items()),
        ),
    )
    return tuple(one for one in splits if len(one.rows) > 1)


def _skills(insights: Insights) -> Split | None:
    if not insights.skills:
        return None
    return Split(
        "skills",
        "Skills asked for most",
        "How many of the open jobs that fit you best ask for what your profile does not show.",
        _rows((clean_text(one.name), one.jobs) for one in insights.skills),
    )


def _most_first(counts: Iterable[tuple[str, int]]) -> tuple[Row, ...]:
    return _rows(sorted(counts, key=lambda one: (-one[1], one[0])))


def _rows(counts: Iterable[tuple[str, int]]) -> tuple[Row, ...]:
    rows = tuple(counts)
    longest = max((count for _, count in rows), default=0)
    if not longest:
        return ()
    return tuple(Row(label, count, round(100 * count / longest)) for label, count in rows)


def _week_words(monday: date, today: date) -> str:
    if today - monday < _WEEK:
        return "This week"
    if today - monday < 2 * _WEEK:
        return "Last week"
    return f"Week of {monday.day} {monday:%B}"


def _market_words(markets: frozenset[Market]) -> str:
    named = [MARKET_NAMES[one] for one in MARKETS if one in markets]
    return " or ".join(named) or "Not clear from the post"
