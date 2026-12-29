"""Puts confirmed facts together as a resume, in the person's own words."""

from collections.abc import Iterable, Iterator, Sequence
from typing import Final

import phonenumbers

from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import ConfirmedFact, FullName, Phone, Residence
from applywell.schemas.resume_document import (
    ContactDetail,
    EntrySection,
    ListSection,
    ResumeDocument,
    ResumeEntry,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.services.career_dates import latest_first, month_and_year
from applywell.services.places import place_words

# Where a page is not A4.
_LETTER_COUNTRIES: Final = frozenset({"US", "CA"})


class NoNameError(Exception):
    def __init__(self) -> None:
        super().__init__("a resume needs the name of the person")


def resume_document(email: str, facts: Sequence[ConfirmedFact]) -> ResumeDocument:
    name = next(_values(facts, FullName), None)
    if name is None:
        raise NoNameError
    home = next(_values(facts, Residence), None)
    return ResumeDocument(
        name=name.name,
        contact=tuple(_contact(email, facts, home)),
        sections=tuple(_sections(facts)),
        paper="letter" if home and home.country in _LETTER_COUNTRIES else "a4",
    )


def _contact(
    email: str, facts: Sequence[ConfirmedFact], home: Residence | None
) -> Iterator[ContactDetail]:
    yield ContactDetail(text=email, address=f"mailto:{email}")
    for phone in _values(facts, Phone):
        number = phonenumbers.parse(phone.number)
        yield ContactDetail(
            text=phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
        )
    if home:
        yield ContactDetail(text=place_words(home))
    for link in _values(facts, Link):
        yield ContactDetail(text=link.url.split("://", 1)[1].rstrip("/"), address=link.url)


def _sections(facts: Sequence[ConfirmedFact]) -> Iterator[EntrySection | ListSection]:
    latest = latest_first(facts)
    if jobs := tuple(map(_job, _values(latest, Job))):
        yield EntrySection(heading="Experience", entries=jobs)
    if skills := tuple(skill.name for skill in _values(facts, Skill)):
        yield ListSection(heading="Skills", items=skills, in_one_line=True)
    if studies := tuple(map(_study, filter(_says_what_or_where, _values(latest, Education)))):
        yield EntrySection(heading="Education", entries=studies)
    if courses := tuple(course.name for course in _values(facts, Certification)):
        yield ListSection(heading="Certifications", items=courses, in_one_line=False)
    if awards := tuple(award.name for award in _values(facts, Achievement)):
        yield ListSection(heading="Achievements", items=awards, in_one_line=False)
    if languages := tuple(language.name for language in _values(facts, Language)):
        yield ListSection(heading="Languages", items=languages, in_one_line=True)


def _job(job: Job) -> ResumeEntry:
    title, *others = filter(None, (job.title, job.employer, job.location))
    return ResumeEntry(
        title=title,
        details=tuple(others),
        period=_period(job.start, job.end, current=job.current),
        points=job.highlights,
    )


def _says_what_or_where(study: Education) -> bool:
    return bool(study.degree_held or study.field or study.institution)


def _study(study: Education) -> ResumeEntry:
    subject = ", ".join(filter(None, (study.degree_held, study.field)))
    title, *others = filter(None, (subject, study.institution, study.result))
    return ResumeEntry(
        title=title, details=tuple(others), period=_period(study.start, study.end, current=False)
    )


def _period(start: PartialDate | None, end: PartialDate | None, *, current: bool) -> str | None:
    until = "Present" if current else month_and_year(end) if end else None
    if start and until:
        return f"{month_and_year(start)} - {until}"
    return f"From {month_and_year(start)}" if start else until


def _values[ValueT](facts: Iterable[ConfirmedFact], kind: type[ValueT]) -> Iterator[ValueT]:
    return (fact.value for fact in facts if isinstance(fact.value, kind))
