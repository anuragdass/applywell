"""Skills, languages and credentials that questions ask about by name, and which of them are
certainly not the same."""

import re
import tomllib
from collections.abc import Iterable, Mapping
from functools import cache, lru_cache
from importlib.resources import files
from typing import Final

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.services.application_answers.wording import plain_words
from applywell.services.job_filter import equal_spellings
from applywell.services.skill_search import skill_spellings

CREDENTIALS: Final = (
    "pmp", "cpa", "cfa", "cissp", "cpr", "cdl", "rn", "osha", "scrum master", "teaching",
    "nursing", "forklift",
)  # fmt: skip
# In plain words C, C++ and C# are one, so an answer about one would count for the others.
_SYMBOL: Final = re.compile(r"[+#]|^.$")
# Two letters stand inside too many other names.
_SHORTEST_PART: Final = 3


class _KnownSkills(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    names: tuple[str, ...]


class _LanguageNames(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    same: tuple[tuple[str, ...], ...]


class _Language(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    name: str
    alpha_2: str | None = None


@cache
def known_skills() -> frozenset[str]:
    listed = skill_spellings()
    grouped = (name for group in listed.group for name in group.spellings)
    more = _KnownSkills.model_validate(_read("known_skills.toml")).names
    return frozenset(_plain_names((*listed.known, *grouped, *more)))


@cache
def known_languages() -> frozenset[str]:
    every = map(_Language.model_validate, pycountry.languages)
    listed = (plain_words(one.name) for one in every if one.alpha_2)
    return frozenset(listed).union(*_same_languages())


def is_certainly_not_asked_about(name: str, asked: str) -> bool:
    """Only where both are known by name, since anything else can be another name for the same."""
    held = plain_words(name)
    names_asked = _names_in(asked)
    return (
        bool(names_asked)
        and held in _all_names()
        and not any(_may_be_one(held, one) for one in names_asked)
    )


def _may_be_one(one: str, other: str) -> bool:
    if other in _spellings().get(one, frozenset((one,))):
        return True
    shorter, longer = sorted((one.replace(" ", ""), other.replace(" ", "")), key=len)
    return len(shorter) >= _SHORTEST_PART and shorter in longer


@lru_cache(maxsize=256)
def _names_in(asked: str) -> frozenset[str]:
    words = f" {asked} "
    return frozenset(name for name in _all_names() if f" {name} " in words)


@cache
def _all_names() -> frozenset[str]:
    return known_skills() | known_languages() | frozenset(CREDENTIALS)


@cache
def _spellings() -> Mapping[str, frozenset[str]]:
    skills = (group.spellings for group in (*equal_spellings().group, *skill_spellings().group))
    groups = (*(frozenset(_plain_names(group)) for group in skills), *_same_languages())
    return {name: group for group in groups for name in group}


@cache
def _same_languages() -> tuple[frozenset[str], ...]:
    listed = _LanguageNames.model_validate(_read("language_names.toml"))
    return tuple(map(frozenset, listed.same))


def _plain_names(names: Iterable[str]) -> Iterable[str]:
    return (plain_words(name) for name in names if _SYMBOL.search(name) is None)


def _read(file: str) -> dict[str, object]:
    return tomllib.loads(files(__package__).joinpath(file).read_text(encoding="utf-8"))
