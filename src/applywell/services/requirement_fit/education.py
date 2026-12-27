"""Whether the confirmed education reaches the degree that is asked for, and its field."""

from typing import Final

from applywell.schemas.open_jobs import WordSet
from applywell.services.requirement_fit.person import NOT_FOUND, Finding, HeldText, Person
from applywell.services.requirement_fit.words import Table, holds_any, stems, without
from applywell.services.skill_names import holds

_BACHELOR: Final = 2


def find_education(words: WordSet, person: Person, table: Table) -> Finding:
    if not person.studies:
        return NOT_FOUND
    asked = _levels(words, table)
    everything = tuple(one.fact_id for one in person.studies)
    levels = {one: _levels(one.words, table) for one in person.studies}
    if not asked:
        return Finding("unclear", everything)
    # "BS/MS" accepts the lower one, and a course named by both reaches the higher.
    enough = [one for one, reached in levels.items() if reached and max(reached) >= min(asked)]
    if not enough:
        known = all(levels.values())
        return Finding("short" if known else "unclear", everything)
    field = without(without(words, _all_levels(table)), table.around_a_field)
    fitting = [one for one in enough if _is_in(field, one)]
    if fitting:
        return Finding("met", tuple(one.fact_id for one in fitting))
    return Finding("unclear", tuple(one.fact_id for one in enough))


def _levels(words: WordSet, table: Table) -> frozenset[int]:
    named = frozenset(
        level for level, written in enumerate(table.degrees) if holds_any(words, written)
    )
    if not named and holds_any(words, table.unnamed_degree):
        return frozenset({_BACHELOR})
    return named


def _all_levels(table: Table) -> tuple[WordSet, ...]:
    written = (*table.degrees, table.unnamed_degree)
    return tuple(phrase for phrases in written for phrase in phrases)


def _is_in(field: WordSet, study: HeldText) -> bool:
    return holds(stems(study.words), stems(field)) if field else True
