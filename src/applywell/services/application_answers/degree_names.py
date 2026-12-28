"""What a list of degrees that does not have the person's own words calls the same level."""

import tomllib
from collections.abc import Sequence
from functools import cache
from importlib.resources import files

from pydantic import BaseModel, ConfigDict, Field

from applywell.services.application_answers.wording import plain_words


class _Level(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    starts: tuple[str, ...] = Field(min_length=1)
    exceptions: tuple[str, ...] = Field(default=(), alias="except")
    called: tuple[str, ...] = Field(min_length=1)


class _Levels(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unfinished: tuple[str, ...]
    level: tuple[_Level, ...]


def names_of_degree(degree: str) -> tuple[str, ...]:
    """The person's own words first."""
    words = plain_words(degree)
    levels = _levels()
    if any(f" {mark} " in f" {words} " for mark in levels.unfinished):
        return (degree,)
    for level in levels.level:
        if _starts(words, level.starts) and not _starts(words, level.exceptions):
            return (degree, *level.called)
    return (degree,)


def _starts(words: str, starts: Sequence[str]) -> bool:
    return any(f"{words} ".startswith(f"{start} ") for start in starts)


@cache
def _levels() -> _Levels:
    listed = files(__package__).joinpath("degree_levels.toml")
    return _Levels.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
