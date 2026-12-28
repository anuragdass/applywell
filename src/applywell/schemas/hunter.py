"""The part of the answers of hunter.io that is used."""

from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field


def _as_list(value: object) -> object:
    return [] if value is None else value


class HunterModel(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class HunterSource(HunterModel):
    uri: str
    still_on_page: bool | None = None


class HunterVerification(HunterModel):
    status: str | None = None


class HunterEmail(HunterModel):
    value: str = Field(repr=False)
    type: str | None = None
    provenance: str | None = None
    confidence: int | None = None
    first_name: str | None = Field(default=None, repr=False)
    position: str | None = Field(default=None, repr=False)
    verification: HunterVerification | None = None
    sources: Annotated[tuple[HunterSource, ...], BeforeValidator(_as_list)] = ()


class HunterCompany(HunterModel):
    organization: str | None = None
    webmail: bool = False
    disposable: bool = False
    emails: Annotated[tuple[HunterEmail, ...], BeforeValidator(_as_list)] = ()


class HunterAnswer(HunterModel):
    data: HunterCompany
