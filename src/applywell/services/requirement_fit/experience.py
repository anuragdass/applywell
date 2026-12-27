"""Whether the confirmed jobs last as long as is asked, in all or in a field of work."""

from collections.abc import Sequence
from uuid import UUID

from applywell.schemas.open_jobs import WordSet
from applywell.schemas.time_worked import TimeWorked
from applywell.services.requirement_fit.person import NOT_FOUND, UNCLEAR, Finding, Person
from applywell.services.requirement_fit.words import Table, without
from applywell.services.time_worked import MONTHS_IN_YEAR, most_years_if_certain, time_worked


def find_years(years: float, person: Person) -> Finding:
    worked = time_worked(person.facts, person.today)
    if not worked.counted and not worked.uncounted:
        return NOT_FOUND
    if _reaches(worked, years):
        return Finding("met", tuple(sorted(worked.counted)))
    own_years = most_years_if_certain(worked)
    if own_years is not None and own_years < years:
        return Finding("short", tuple(sorted(worked.counted)), years_short=years - own_years)
    return UNCLEAR


def find_years_in(years: float, jobs: Sequence[UUID], person: Person) -> Finding:
    """`jobs` are those in the field."""
    in_all = find_years(years, person)
    # Nobody worked in one field for longer than they worked.
    if in_all.standing == "short":
        return in_all
    worked = time_worked((fact for fact in person.facts if fact.id in jobs), person.today)
    if _reaches(worked, years):
        return Finding("met", tuple(sorted(worked.counted)))
    return Finding("unclear", tuple(jobs)) if jobs else NOT_FOUND


def names_no_field(words: WordSet, table: Table) -> bool:
    return not without(words, table.general_experience)


def _reaches(worked: TimeWorked, years: float) -> bool:
    return worked.fewest_months >= years * MONTHS_IN_YEAR
