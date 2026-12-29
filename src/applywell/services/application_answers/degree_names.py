"""What a list of degrees that does not have the person's own words calls the same level."""

import re
import tomllib
from collections.abc import Iterable
from functools import cache
from importlib.resources import files
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.career import Education
from applywell.services.application_answers.wording import plain_words

_PLURAL: Final = re.compile(r"\b(bachelor|master|associate)s\b")
_BETWEEN_RESULTS: Final = re.compile(r"[;()]|,\s")
_GRADE: Final = r"(?:(?:final|overall) )?(?:grade|gpa|cgpa|percentage|percentile|marks)"
# Of its groups one has to be there: "60" or "3/4" can as well count courses.
_MARK: Final = re.compile(
    rf"({_GRADE}:? )?"
    r"(?:([a-d][+-]?)|\d{1,3}([.,]\d{1,2})?\s?(%)?(?:\s?/\s?(?:4|5|7|10|20|100)(?:\.0{1,2})?)?)"
    rf"( {_GRADE})?"
)


class _Level(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    names: frozenset[str] = Field(min_length=1)
    called: tuple[str, ...] = Field(min_length=1)


class _Listed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    honours: frozenset[str]
    subjects: frozenset[str]
    results: frozenset[str]
    not_a_school: frozenset[str]
    level: tuple[_Level, ...]


def names_of_degree(study: Education) -> tuple[str, ...]:
    """The person's own words first, and nothing else unless the degree was certainly reached."""
    if not study.degree:
        return ()
    if not _says_nothing_against_it(study):
        return (study.degree,)
    words = _PLURAL.sub(r"\1", plain_words(study.degree))
    level = next((one for one in _listed().level if _is_whole(words, one.names)), None)
    return (study.degree, *(level.called if level else ()))


def _is_whole(words: str, names: Iterable[str]) -> bool:
    """A name, perhaps with its subject and honours, and perhaps with its abbreviation."""
    name, honours = _any_of(names), _any_of(_listed().honours)
    beside = rf"(?: (?:in |of )?{_subject()})?(?: {honours})?"
    return re.fullmatch(rf"{name}(?: {honours})?{beside}(?: {name}{beside})?", words) is not None


def _says_nothing_against_it(study: Education) -> bool:
    subject, school = plain_words(study.field or ""), plain_words(study.institution or "")
    return (
        (not subject or re.fullmatch(_subject(), subject) is not None)
        and _listed().not_a_school.isdisjoint(school.split())
        and all(map(_is_a_result, _BETWEEN_RESULTS.split(study.result or "")))
    )


def _is_a_result(said: str) -> bool:
    written = said.strip().casefold()
    if not written or plain_words(written) in _listed().results:
        return True
    mark = _MARK.fullmatch(written)
    return mark is not None and any(mark.groups())


@cache
def _subject() -> str:
    one = _any_of(_listed().subjects)
    return rf"{one}(?:(?: and| with)? {one}){{0,2}}"


def _any_of(phrases: Iterable[str]) -> str:
    return f"(?:{'|'.join(map(re.escape, phrases))})"


@cache
def _listed() -> _Listed:
    listed = files(__package__).joinpath("degree_levels.toml")
    return _Listed.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
