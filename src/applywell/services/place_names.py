import tomllib
import unicodedata
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from types import MappingProxyType
from typing import Literal

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.schemas.job_places import PlaceNames
from applywell.services.countries import country_names, iso_countries

type NameKind = Literal["city", "region", "code", "abbreviation"]

_STATES_FROM = ("US", "IN")


@dataclass(frozen=True, slots=True)
class Meaning:
    kind: NameKind
    countries: frozenset[str]
    usual: str | None = None


@dataclass(frozen=True, slots=True)
class Gazetteer:
    names: Mapping[tuple[str, ...], Meaning]
    codes: Mapping[str, Meaning]
    longest_from: Mapping[str, int]


class _Subdivision(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    code: str
    country_code: str
    name: str
    type: str


def fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(
        character
        for character in decomposed
        if unicodedata.category(character) not in ("Mn", "Me", "Cf")
    )


def words_of(name: str) -> tuple[str, ...]:
    return tuple(fold(name).casefold().replace(".", "").replace("-", " ").split())


@cache
def gazetteer() -> Gazetteer:
    listed = files(__package__).joinpath("place_names.toml")
    extra = PlaceNames.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
    subdivisions = (_Subdivision.model_validate(record) for record in pycountry.subdivisions)
    states = tuple(state for state in subdivisions if state.country_code in _STATES_FROM)
    names = _names(extra, states)
    codes = _codes(extra, states)
    return Gazetteer(
        names=MappingProxyType(names),
        codes=MappingProxyType(codes),
        longest_from=MappingProxyType(_longest_from(names)),
    )


def _longest_from(names: dict[tuple[str, ...], Meaning]) -> dict[str, int]:
    longest: dict[str, int] = {}
    for words in names:
        longest[words[0]] = max(len(words), longest.get(words[0], 0))
    return longest


def _names(extra: PlaceNames, states: tuple[_Subdivision, ...]) -> dict[tuple[str, ...], Meaning]:
    names: dict[tuple[str, ...], Meaning] = {}
    for name, country, kind in _listed_names(extra, states):
        words = words_of(name)
        known = names.get(words)
        both = frozenset({country}) | (known.countries if known else frozenset())
        names[words] = Meaning(kind, both, next(iter(both)) if len(both) == 1 else None)
    for name, shared in extra.shared.items():
        kind = "city" if shared.is_city else "region"
        names[words_of(name)] = Meaning(kind, frozenset(shared.countries), shared.usual)
    return names


def _listed_names(
    extra: PlaceNames, states: tuple[_Subdivision, ...]
) -> Iterator[tuple[str, str, NameKind]]:
    for country, name in country_names().items():
        yield name, country, "region"
    for record in iso_countries():
        for name in filter(None, (record.name, record.official_name)):
            yield name, record.alpha_2, "region"
    for state in states:
        yield state.name, state.country_code, "region"
    tables: tuple[tuple[dict[str, tuple[str, ...]], NameKind], ...] = (
        (extra.cities, "city"),
        (extra.regions, "region"),
        (extra.abbreviations, "abbreviation"),
    )
    for table, kind in tables:
        for country, listed in table.items():
            for name in listed:
                yield name, country, kind


def _codes(extra: PlaceNames, states: tuple[_Subdivision, ...]) -> dict[str, Meaning]:
    codes: dict[str, set[str]] = {}
    for record in iso_countries():
        codes.setdefault(record.alpha_2.casefold(), set()).add(record.alpha_2)
    plainly_states: set[str] = set()
    for state in states:
        if state.country_code != "US":
            continue
        code = state.code.removeprefix("US-")
        codes.setdefault(code.casefold(), set()).add(state.country_code)
        if state.type != "Outlying area" and code not in extra.doubtful_state_codes:
            plainly_states.add(code.casefold())
    for country, listed in extra.codes.items():
        for code in listed:
            codes.setdefault(code.casefold(), set()).add(country)
    return {
        code: Meaning("code", frozenset(found), "US" if code in plainly_states else None)
        for code, found in codes.items()
    }
