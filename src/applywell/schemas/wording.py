"""The words that may replace each other, as listed beside the code that reads them."""

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict


class Wording(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    phrases: Mapping[str, str]
    equal: tuple[frozenset[str], ...]
    says_nothing: frozenset[str]
    denies_what_follows: frozenset[str]
    still_denied: frozenset[str]
    denies_its_clause: frozenset[str]
    less: frozenset[str]
    more: frozenset[str]
    better_when_less: frozenset[str]
    better_when_more: frozenset[str]
    measured_by: frozenset[str]
