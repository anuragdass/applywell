"""What the model is told of a person: numbered lines, each tied to the facts it comes from.

Name, email, phone, links and work permission stay out. Code answers what asks for them.
"""

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final
from uuid import UUID

from applywell.schemas.career import Achievement, Certification, Education, Job, Language, Skill
from applywell.schemas.profile import ConfirmedFact, JobPreferences, Residence
from applywell.schemas.resume_facts import PartialDate
from applywell.services.application_answers.degree_names import names_of_degree
from applywell.services.application_answers.settled_questions import (
    AcceptsWorkplaces,
    FoundOnOwnPage,
    HasWorked,
    HoldsDegree,
    LivesIn,
    Settles,
    WouldMove,
)
from applywell.services.application_answers.wording import plain_words
from applywell.services.places import place_spellings, place_words
from applywell.services.time_worked import time_worked

FOUND_HERE: Final = "This job was found on the careers page of the employer's own website."
_MONTHS_IN_YEAR: Final = 12


@dataclass(frozen=True, slots=True)
class KnownFact:
    text: str
    fact_ids: tuple[UUID, ...] = ()
    detail_of: str | None = None
    """The line this one belongs to, without which it says too little."""
    settles: Settles | None = None
    """What a question has to ask about, and nothing else, for a no to rest on this line. Jobs and
    skills settle nothing, since the profile may not list them all."""

    @property
    def whole_text(self) -> str:
        return self.text if self.detail_of is None else f"{self.detail_of} {self.text}"


_SAID_AS: Final[Mapping[str, str]] = {
    "certification": "Certification",
    "language": "Speaks",
    "skill": "Skill",
    "achievement": "Achievement",
}


def known_facts(
    facts: Sequence[ConfirmedFact], *, today: date, max_bytes: int
) -> tuple[KnownFact, ...]:
    """As many as fit, the most telling first. What is left out is simply not known."""
    chosen: list[KnownFact] = []
    left = max_bytes
    for known in _most_telling_first(facts, today):
        left -= len(known.text.encode()) + 1
        if left < 0:
            break
        chosen.append(known)
    return tuple(chosen)


def facts_about_work(
    facts: Sequence[ConfirmedFact], *, today: date, max_bytes: int
) -> tuple[KnownFact, ...]:
    """What the person did and can do, without where they live and what they look for."""
    work = [fact for fact in facts if not isinstance(fact.value, JobPreferences | Residence)]
    known = known_facts(work, today=today, max_bytes=max_bytes)
    return tuple(fact for fact in known if fact.fact_ids)


def _most_telling_first(facts: Sequence[ConfirmedFact], today: date) -> Iterator[KnownFact]:
    yield KnownFact(FOUND_HERE, settles=FoundOnOwnPage())
    studies = tuple(_held(facts, Education))
    jobs = sorted(_held(facts, Job), key=lambda held: _latest_first(held[1]), reverse=True)
    country = next((home.country for _, home in _held(facts, Residence)), None)
    for fact in facts:
        match fact.value:
            case Residence() as home:
                yield KnownFact(
                    f"Lives in {place_words(home)}.", (fact.id,), settles=_lives_in(home)
                )
            case JobPreferences() as wanted:
                yield from _preferences(fact.id, wanted, country)
            case _:
                pass
    yield from _time_worked(facts, today)
    yield from (KnownFact(_job_line(job), (fact_id,)) for fact_id, job in jobs)
    for fact in facts:
        match fact.value:
            case Education() as study:
                settles = _holds(study, today, is_only=len(studies) == 1)
                yield KnownFact(_study_line(study), (fact.id,), settles=settles)
            case Certification() | Language() | Skill() | Achievement() as held:
                said = f"{_SAID_AS[held.kind]}: {held.name.removesuffix('.')}."
                yield KnownFact(said, (fact.id,))
            case _:
                pass
    for fact_id, job in jobs:
        for highlight in job.highlights:
            yield KnownFact(f"There: {highlight}", (fact_id,), detail_of=_job_line(job))


def _held[ValueT](
    facts: Iterable[ConfirmedFact], kind: type[ValueT]
) -> Iterator[tuple[UUID, ValueT]]:
    return ((fact.id, fact.value) for fact in facts if isinstance(fact.value, kind))


def _latest_first(job: Job) -> tuple[bool, int, int]:
    last = job.end or job.start
    return (job.current, last.year if last else 0, (last.month or 0) if last else 0)


def _preferences(fact_id: UUID, wanted: JobPreferences, country: str | None) -> Iterator[KnownFact]:
    yield KnownFact(f"Looks for work as: {', '.join(wanted.roles)}.", (fact_id,))
    names = {"remote": "remote", "hybrid": "partly in an office", "onsite": "fully on site"}
    places = ", ".join(names[one] for one in sorted(wanted.workplaces))
    yield KnownFact(
        f"Accepts jobs that are: {places}.",
        (fact_id,),
        settles=AcceptsWorkplaces(wanted.workplaces),
    )
    moves = "Is" if wanted.open_to_relocation else "Is not"
    yield KnownFact(
        f"{moves} willing to move to another city for a job.",
        (fact_id,),
        settles=WouldMove(wanted.open_to_relocation, country),
    )


def _lives_in(home: Residence) -> LivesIn:
    spellings = place_spellings(place_words(home))
    names = {plain_words(name) for part in spellings for name in part}
    return LivesIn(frozenset(names), home.country)


def _holds(study: Education, today: date, *, is_only: bool) -> HoldsDegree | None:
    """None for a degree that the profile does not show as finished."""
    if not study.degree or study.end is None or study.end.year >= today.year:
        return None
    return HoldsDegree(frozenset(map(plain_words, names_of_degree(study.degree))), is_only)


def _time_worked(facts: Sequence[ConfirmedFact], today: date) -> Iterator[KnownFact]:
    worked = time_worked(facts, today)
    years = worked.fewest_months // _MONTHS_IN_YEAR
    # Dates without a month can leave the full years open.
    if worked.uncounted or years != worked.most_months // _MONTHS_IN_YEAR or not years:
        return
    counted = tuple(fact.id for fact in facts if fact.id in worked.counted)
    total = f"Has worked for {years} full years in all jobs together."
    yield KnownFact(total, counted, settles=HasWorked(years))


def _job_line(job: Job) -> str:
    role = job.title or "a job"
    employer = f" at {job.employer}" if job.employer else ""
    place = f" in {job.location}" if job.location else ""
    return f"Worked as {role}{employer}{place}{_period(job.start, job.end, current=job.current)}."


def _study_line(study: Education) -> str:
    subject = " in ".join(filter(None, (study.degree, study.field))) or "a course"
    school = f" at {study.institution}" if study.institution else ""
    result = f", result {study.result}" if study.result else ""
    return f"Studied {subject}{school}{_period(study.start, study.end)}{result}."


def _period(start: PartialDate | None, end: PartialDate | None, *, current: bool = False) -> str:
    since = f" from {_written(start)}" if start else ""
    if current:
        return f"{since} until today, the present job"
    return f"{since} until {_written(end)}" if end else since


def _written(moment: PartialDate) -> str:
    if moment.month is None:
        return str(moment.year)
    return f"{date(moment.year, moment.month, 1):%B} {moment.year}"
