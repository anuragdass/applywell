from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from applywell.schemas.profile import CountryCode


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
