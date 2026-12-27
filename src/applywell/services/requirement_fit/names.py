"""Whether the profile names a skill, a certificate or a language that is asked for."""

from collections.abc import Iterable

from applywell.schemas.open_jobs import WordSet
from applywell.schemas.requirement_fit import Standing
from applywell.services.requirement_fit.person import (
    NOT_FOUND,
    Finding,
    HeldText,
    Person,
)
from applywell.services.requirement_fit.words import Table, holds_any, stems, without
from applywell.services.skill_names import Vocabulary, holds


def find_skill(name: str, words: WordSet, person: Person, vocabulary: Vocabulary) -> Finding:
    asked = {meaning.skill for meaning in vocabulary.meanings(name)}
    found = tuple(dict.fromkeys(person.skills[skill] for skill in asked & person.skills.keys()))
    if found and asked <= person.skills.keys():
        return Finding("met", found)
    if found:
        return Finding("unclear", found)
    # A name inside a longer one can be another thing, as React in React Native, and a point
    # about a job can name what others did there.
    near = [
        *(one for one in person.names if _is_part(one.words, words)),
        *_that_hold(words, (*person.titles, *person.studies, *person.points), vocabulary),
    ]
    return _shown("unclear", near)


def find_certificate(name: str, words: WordSet, person: Person, table: Table) -> Finding:
    core = without(words, table.around_a_certificate)
    held = [one for one in person.certificates if core and holds(one.words, core)]
    return _shown("met", held)


def find_language(words: WordSet, person: Person, table: Table) -> Finding:
    asked = frozenset(without(words, table.around_a_language))
    held = [
        one
        for one in person.languages
        if asked & frozenset(without(one.words, table.around_a_language))
    ]
    enough = [one for one in held if not holds_any(one.words, table.little_of_a_language)]
    return _shown("met", enough) if enough else _shown("unclear", held)


def titles_naming(words: WordSet, person: Person) -> tuple[HeldText, ...]:
    """The jobs whose title names a field of work, whether as the trade or as who works in it."""
    subject = stems(words)
    return tuple(one for one in person.titles if subject and holds(stems(one.words), subject))


def _is_part(one: WordSet, other: WordSet) -> bool:
    shorter, longer = sorted((one, other), key=len)
    return bool(shorter) and holds(longer, shorter)


def _that_hold(
    words: WordSet, texts: Iterable[HeldText], vocabulary: Vocabulary
) -> tuple[HeldText, ...]:
    if not words or not vocabulary.is_unmistakable(words):
        return ()
    return tuple(one for one in texts if holds(one.words, words))


def _shown(standing: Standing, held: Iterable[HeldText]) -> Finding:
    fact_ids = tuple(dict.fromkeys(one.fact_id for one in held))
    return Finding(standing, fact_ids) if fact_ids else NOT_FOUND
