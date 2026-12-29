"""How a place is written, and how lists of places may write it instead."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from types import MappingProxyType
from typing import Final

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.schemas.place_names import folded_place_name
from applywell.schemas.profile import Residence
from applywell.services.countries import country_names, iso_countries


class _Region(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    code: str
    name: str


# As forms and people write them. The ISO names hold none of these.
_SHORT_NAMES: Final[Mapping[str, tuple[str, ...]]] = {
    "AE": ("UAE",),
    "GB": ("UK",),
    "US": ("US", "America"),
}


@dataclass(frozen=True, slots=True)
class SpelledHome:
    """Where a person lives, each part with its other names and codes."""

    city: str
    region: tuple[str, ...]
    """Empty unless it is a known one of the country."""
    country: tuple[str, ...]


def place_words(home: Residence) -> str:
    return ", ".join(filter(None, (home.city, home.region, country_names()[home.country])))


def home_spellings(home: Residence) -> SpelledHome:
    region = home.region or ""
    known = _regions_by_name(home.country).get(folded_place_name(region), ())
    return SpelledHome(
        city=home.city,
        region=_with(region, known) if known else (),
        country=_names_of_countries()[home.country],
    )


def place_spellings(place: str) -> tuple[tuple[str, ...], ...]:
    """The parts of a place, from the city to the country, each with its other names and codes."""
    parts = [part for part in map(str.strip, place.split(",")) if part] or [place]
    before, written, country = _country_at_the_end(parts)
    if country is None:
        return tuple((part,) for part in parts)
    named = _with(written, _names_of_countries()[country])
    if not before:
        return (named,)
    city, *regions = before
    known = _regions_by_name(country)
    return (
        (city,),
        *(_with(region, known.get(folded_place_name(region), ())) for region in regions),
        named,
    )


def _country_at_the_end(parts: Sequence[str]) -> tuple[Sequence[str], str, str | None]:
    """The names of some countries hold a comma themselves."""
    for start in range(len(parts)):
        written = ", ".join(parts[start:])
        if country := _countries_by_name().get(folded_place_name(written)):
            return parts[:start], written, country
    return parts, "", None


def _with(written: str, others: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys((written, *others)))


@cache
def _names_of_countries() -> Mapping[str, tuple[str, ...]]:
    everyday = country_names()
    return MappingProxyType(
        {
            one.alpha_2: tuple(
                dict.fromkeys(
                    filter(
                        None,
                        (
                            everyday[one.alpha_2],
                            one.name,
                            one.common_name,
                            one.official_name,
                            one.alpha_3,
                            *_SHORT_NAMES.get(one.alpha_2, ()),
                        ),
                    )
                )
            )
            for one in iso_countries()
        }
    )


@cache
def _countries_by_name() -> Mapping[str, str]:
    return MappingProxyType(
        {
            folded_place_name(name): country
            for country, names in _names_of_countries().items()
            for name in names
        }
    )


@cache
def _regions_by_name(country: str) -> Mapping[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for region in map(_Region.model_validate, pycountry.subdivisions):
        of_country, _, code = region.code.partition("-")
        if of_country == country:
            names = (region.name, code)
            found |= dict.fromkeys(map(folded_place_name, names), names)
    return MappingProxyType(found)
