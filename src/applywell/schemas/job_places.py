from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from applywell.schemas.jobs import JobPosting, RejectedPosting
from applywell.schemas.profile import CountryCode, Market


class JobPlaces(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    markets: frozenset[Market]
    has_unplaced_text: bool

    @property
    def only_elsewhere(self) -> bool:
        return not self.markets and not self.has_unplaced_text


class PlacedPosting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    posting: JobPosting
    places: JobPlaces


class PlacedListing(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    postings: tuple[PlacedPosting, ...]
    rejected: tuple[RejectedPosting, ...]


class SharedName(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    countries: tuple[CountryCode, ...]
    usual: CountryCode | None = None
    is_city: bool

    @model_validator(mode="after")
    def _usual_is_one_of_them(self) -> Self:
        if self.usual is not None and self.usual not in self.countries:
            raise ValueError("the usual country is not one of the countries")
        return self


class PlaceNames(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cities: dict[CountryCode, tuple[str, ...]]
    regions: dict[CountryCode, tuple[str, ...]]
    codes: dict[CountryCode, tuple[str, ...]]
    abbreviations: dict[CountryCode, tuple[str, ...]]
    shared: dict[str, SharedName]
    doubtful_state_codes: tuple[str, ...]
