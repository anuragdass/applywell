"""How a place is written, and how lists of places may write it instead."""

from collections.abc import Mapping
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


# People there say with right that they live in the larger country, and with right that they do not.
_PART_OF: Final[Mapping[str, str]] = {
    **dict.fromkeys(("AS", "GU", "MP", "PR", "UM", "VI"), "US"),
    **dict.fromkeys(("AI", "BM", "FK", "GG", "GI", "IM", "JE", "KY", "MS", "TC", "VG"), "GB"),
    **dict.fromkeys(("GF", "GP", "MF", "MQ", "NC", "PF", "PM", "RE", "WF", "YT"), "FR"),
    **dict.fromkeys(("AW", "BQ", "CW", "SX"), "NL"),
    **dict.fromkeys(("FO", "GL"), "DK"),
    **dict.fromkeys(("HK", "MO"), "CN"),
    **dict.fromkeys(("CC", "CX", "NF"), "AU"),
    "AX": "FI",
    "SJ": "NO",
}


def with_larger_country(countries: frozenset[str]) -> frozenset[str]:
    return countries.union(_PART_OF[one] for one in countries if one in _PART_OF)


def place_words(home: Residence) -> str:
    return ", ".join(filter(None, (home.city, home.region, country_names()[home.country])))


def place_spellings(place: str) -> tuple[tuple[str, ...], ...]:
    """The parts of a place, from the city to the country, each with its other names and codes."""
    city, *others = [part for part in map(str.strip, place.split(",")) if part] or [place]
    if not others:
        alone = _countries_by_name().get(folded_place_name(city))
        return (_with(city, _names_of_countries()[alone] if alone else ()),)
    *regions, last = others
    country = _countries_by_name().get(folded_place_name(last))
    if country is None:
        return tuple((part,) for part in (city, *others))
    known = _regions_by_name(country)
    return (
        (city,),
        *(_with(region, known.get(folded_place_name(region), ())) for region in regions),
        _with(last, _names_of_countries()[country]),
    )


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
