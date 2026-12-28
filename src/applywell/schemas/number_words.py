"""The words that write, limit and surround a number, as listed beside the code that reads them."""

from collections.abc import Mapping
from functools import cached_property

from pydantic import BaseModel, ConfigDict


class NumberWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scales: frozenset[str]
    amounts: frozenset[str]
    directions: frozenset[str]
    currencies: frozenset[str]
    for_each: frozenset[str]
    shares: frozenset[str]
    takes_away: frozenset[str]
    measures: frozenset[str]
    denials: frozenset[str]
    modest: frozenset[str]
    modest_before_a_verb: frozenset[str]
    nothing_of: frozenset[str]
    still_denied: frozenset[str]
    improves: frozenset[str]
    better_when_less: frozenset[str]
    rises: frozenset[str]
    falls: frozenset[str]
    links: frozenset[str]
    digits: Mapping[str, str]
    limits: Mapping[str, str]
    how_often: Mapping[str, str]
    months: Mapping[str, str]
    opposites: tuple[tuple[frozenset[str], frozenset[str]], ...]

    @cached_property
    def values(self) -> Mapping[str, str]:
        """What each word for a number is worth. Those without digits are worth themselves."""
        return {**self.digits, **{word: word for word in self.scales | self.amounts}}

    @cached_property
    def sides(self) -> tuple[tuple[frozenset[str], frozenset[str]], ...]:
        """Each word with those that say the opposite, seen from both sides."""
        pairs = ((self.rises, self.falls), *self.opposites)
        return tuple(sides for one, other in pairs for sides in ((one, other), (other, one)))
