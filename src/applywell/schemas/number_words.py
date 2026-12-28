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
    links: frozenset[str]
    digits: Mapping[str, str]
    limits: Mapping[str, str]
    how_often: Mapping[str, str]
    months: Mapping[str, str]

    @cached_property
    def values(self) -> Mapping[str, str]:
        """What each word for a number is worth. Those without digits are worth themselves."""
        return {**self.digits, **{word: word for word in self.scales | self.amounts}}
