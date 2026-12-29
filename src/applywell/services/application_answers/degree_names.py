"""What a list of degrees that does not have the person's own words calls the same level."""

import re
import tomllib
from collections.abc import Iterable
from functools import cache
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, Field

from applywell.schemas.career import Education
from applywell.services.application_answers.wording import plain_words


class _Level(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    names: frozenset[str] = Field(min_length=1)
    called: tuple[str, ...] = Field(min_length=1)


class _Levels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    honours: tuple[str, ...]
    subjects: frozenset[str]
    unfinished: frozenset[str]
    level: tuple[_Level, ...]


def names_of_degree(study: Education) -> tuple[str, ...]:
    """The person's own words first, and nothing else where those are not a whole degree."""
    if not study.degree:
        return ()
    words = plain_words(study.degree)
    subjects = _levels().subjects | {plain_words(study.field or "")}
    reached = (one for one in _levels().level if _is_whole(words, one.names, subjects))
    level = next(reached, None) if _seems_finished(study) else None
    return (study.degree, *(level.called if level else ()))


def _is_whole(words: str, names: Iterable[str], subjects: Iterable[str]) -> bool:
    name, subject, honours = map(_any_of, (names, subjects, _levels().honours))
    whole = rf"{name}(?: {honours})?(?: (?:in |of )?{subject})?(?: {honours})?"
    return re.fullmatch(whole, words) is not None


def _seems_finished(study: Education) -> bool:
    said = plain_words(f"{study.field or ''} {study.result or ''}")
    return _levels().unfinished.isdisjoint(said.split())


def _any_of(phrases: Iterable[str]) -> str:
    return f"(?:{'|'.join(map(re.escape, filter(None, phrases)))})"


@cache
def _levels() -> _Levels:
    listed = files(__package__).joinpath("degree_levels.toml")
    return _Levels.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
