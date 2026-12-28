import unicodedata
from collections.abc import Mapping
from functools import cache
from types import MappingProxyType

import phonenumbers
import pycountry
from pydantic import BaseModel, ConfigDict

_LISTED_FIRST = ("US", "IN")
# Where the standard lists a country the way a catalogue does, the name people say.
_EVERYDAY_NAMES = {
    "BN": "Brunei",
    "CD": "Democratic Republic of the Congo",
    "FK": "Falkland Islands",
    "FM": "Micronesia",
    "MF": "Saint Martin",
    "PS": "Palestine",
    "RU": "Russia",
    "SX": "Sint Maarten",
    "VA": "Vatican City",
    "VG": "British Virgin Islands",
    "VI": "U.S. Virgin Islands",
}


class Country(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    alpha_2: str
    alpha_3: str
    name: str
    common_name: str | None = None
    official_name: str | None = None


def _sort_key(named: tuple[str, str]) -> str:
    return unicodedata.normalize("NFKD", named[1]).casefold()


@cache
def iso_countries() -> tuple[Country, ...]:
    return tuple(Country.model_validate(record) for record in pycountry.countries)


@cache
def country_names() -> Mapping[str, str]:
    names = {
        record.alpha_2: _EVERYDAY_NAMES.get(record.alpha_2, record.common_name or record.name)
        for record in iso_countries()
    }
    first = [(code, names.pop(code)) for code in _LISTED_FIRST]
    return MappingProxyType(dict(first + sorted(names.items(), key=_sort_key)))


@cache
def dialing_codes() -> Mapping[str, str]:
    return MappingProxyType(
        {
            country: f"{name} (+{number})"
            for country, name in country_names().items()
            if (number := phonenumbers.country_code_for_region(country))
        }
    )
