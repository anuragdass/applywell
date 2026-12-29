"""For how long an answer of the person counts, and whether their profile still says the same."""

import calendar
import hashlib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

from applywell.schemas.application_answers import RestsOn
from applywell.schemas.career import Certification, Education, Job, Language, Link, Skill
from applywell.schemas.profile import (
    ConfirmedFact,
    FullName,
    Residence,
    WorkEligibility,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.names_asked_about import is_certainly_not_asked_about
from applywell.services.application_answers.wording import plain_words
from applywell.services.career_dates import latest_first
from applywell.services.company_names import without_legal_form
from applywell.services.time_worked import MONTHS_IN_YEAR, time_worked

_LASTING: Final[frozenset[RestsOn]] = frozenset(("home", "name", "link", "nothing"))
_FOR_WHAT_LASTS: Final = timedelta(days=365)
_FOR_WHAT_CHANGES: Final = timedelta(days=90)
_WHILE_SOMETHING_ENDS: Final = timedelta(days=30)
_WHILE_A_YEAR_IS_COMPLETED: Final = timedelta(days=7)
_WORDS_OF_PORTFOLIOS: Final = frozenset(("portfolio", "website", "personal", "blog"))


@dataclass(frozen=True, slots=True)
class Basis:
    """What in the profile an answer goes with."""

    part: RestsOn
    about: str | None = None
    """The question in plain words where it names one skill or the like, and the kind of permission
    where it is about one country."""


def facts_key(basis: Basis | None, facts: Sequence[ConfirmedFact]) -> str:
    """Another one as soon as what the answer goes with has changed. Of the whole profile when it
    is not known what that is."""
    said = (
        (fact.value.model_dump_json() for fact in facts)
        if basis is None
        else _what_it_goes_with(basis, facts)
    )
    return hashlib.sha256("\n".join(sorted(said)).encode()).hexdigest()


def counts_until(basis: Basis, facts: Sequence[ConfirmedFact], *, today: date) -> date:
    """The last day. A course that ends or a further year of experience changes the answer although
    nobody touches the profile."""
    latest = today + (_FOR_WHAT_LASTS if basis.part in _LASTING else _FOR_WHAT_CHANGES)
    match basis.part:
        case "study":
            ends = [fact.value.end for fact in facts if isinstance(fact.value, Education)]
        case "job" | "notice":
            ends = [job.end for job in _present_jobs(facts)]
        case "experience" | "skill":
            return _until_years_are_added(facts, today, latest)
        case _:
            return latest
    return min((latest, *(_until_it_ends(end, today) for end in ends if _is_ahead(end, today))))


def _what_it_goes_with(basis: Basis, facts: Sequence[ConfirmedFact]) -> Iterator[str]:
    if basis.part in ("job", "notice"):
        yield from map(_without_its_points, _present_jobs(facts))
        return
    for fact in facts:
        match basis.part, fact.value:
            case (
                ("home", Residence())
                | ("name", FullName())
                | ("study", Education())
                | ("languages", Language())
            ):
                yield fact.value.model_dump_json()
            case (("experience" | "skill"), Job() as job):
                yield _without_its_points(job)
            case (
                ("skill" | "language" | "certificate"),
                (Skill() | Language() | Certification()) as named,
            ):
                if not is_certainly_not_asked_about(named.name, basis.about or ""):
                    yield named.model_dump_json()
            case "link", Link() as link:
                if _is_the_link_asked_for(link, basis.about):
                    yield link.model_dump_json()
            case "permission", WorkEligibility() as permission:
                if basis.about in (None, permission.kind):
                    yield permission.model_dump_json()
            case _:
                pass


def names_in_the_profile(basis: Basis, facts: Sequence[ConfirmedFact]) -> frozenset[str]:
    """In plain words, what the profile calls the things that such an answer may name."""
    match basis.part:
        case "job":
            names = _names_of_jobs(_present_jobs(facts))
        case "experience" | "skill":
            names = _names_of_jobs(fact.value for fact in facts if isinstance(fact.value, Job))
        case "study":
            names = _names_of_courses(facts)
        case "home":
            names = (
                name
                for fact in facts
                if isinstance(fact.value, Residence)
                for name in (fact.value.city, fact.value.region)
            )
        case _:
            return frozenset()
    return frozenset(filter(None, (plain_words(name) for name in names if name)))


def _names_of_jobs(jobs: Iterable[Job]) -> Iterator[str | None]:
    for job in jobs:
        yield from (job.title, job.employer, without_legal_form(job.employer or ""))


def _names_of_courses(facts: Sequence[ConfirmedFact]) -> Iterator[str | None]:
    for fact in facts:
        if isinstance(fact.value, Education):
            course = fact.value
            yield from (course.institution, course.degree, course.field)
            for day in filter(None, (course.start, course.end)):
                yield from _ways_to_write(day)


def _ways_to_write(day: PartialDate) -> Iterator[str]:
    yield str(day.year)
    if day.month:
        for month in (calendar.month_name[day.month], calendar.month_abbr[day.month]):
            yield f"{month} {day.year}"


def _present_jobs(facts: Sequence[ConfirmedFact]) -> list[Job]:
    """The current ones, or else the last one."""
    jobs = [
        fact.value
        for fact in latest_first(fact for fact in facts if isinstance(fact.value, Job))
        if isinstance(fact.value, Job)
    ]
    current = [job for job in jobs if job.current]
    return current or jobs[:1]


def _without_its_points(job: Job) -> str:
    return job.model_dump_json(exclude={"highlights", "location"})


def _is_the_link_asked_for(link: Link, asked: str | None) -> bool:
    words = set((asked or "").split())
    match link.link_kind:
        case "portfolio":
            return not words.isdisjoint(_WORDS_OF_PORTFOLIOS)
        case "other":
            return words.isdisjoint(("linkedin", "github", *_WORDS_OF_PORTFOLIOS))
        case kind:
            return kind in words


def _is_ahead(end: PartialDate | None, today: date) -> bool:
    return end is not None and _last_day(end.year, end.month or MONTHS_IN_YEAR) >= today


def _until_it_ends(end: PartialDate | None, today: date) -> date:
    """In the month or year itself it may be over any day, so the answer counts for less long."""
    if end is None:
        return date.max
    first = date(end.year, end.month or 1, 1)
    if today < first:
        return first - timedelta(days=1)
    last = _last_day(end.year, end.month or MONTHS_IN_YEAR)
    return min(last, today + _WHILE_SOMETHING_ENDS)


def _until_years_are_added(facts: Sequence[ConfirmedFact], today: date, latest: date) -> date:
    last = _last_day(today.year, today.month)
    if _completes_a_year_in(today, facts):
        return min(last, today + _WHILE_A_YEAR_IS_COMPLETED)
    while last < latest and not _completes_a_year_in(last + timedelta(days=1), facts):
        next_day = last + timedelta(days=1)
        last = _last_day(next_day.year, next_day.month)
    return min(last, latest)


def _completes_a_year_in(month: date, facts: Sequence[ConfirmedFact]) -> bool:
    """On which day of it is not known. The first and the last month of a job count in full, so its
    years are complete by the end of the month before."""
    before = month.replace(day=1) - timedelta(days=1)
    earlier = before.replace(day=1) - timedelta(days=1)
    return _full_years(facts, before) != _full_years(facts, earlier)


def _full_years(facts: Sequence[ConfirmedFact], day: date) -> tuple[int, int]:
    worked = time_worked(facts, day)
    return worked.fewest_months // MONTHS_IN_YEAR, worked.most_months // MONTHS_IN_YEAR


def _last_day(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])
