"""One reason for or against a job, and how lengths of time are written in it."""

from collections.abc import Sequence
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from applywell.web.hidden_characters import clean_label, clean_text

MONTHS_IN_YEAR: Final = 12


class ReasonLink(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    words: str = Field(min_length=1)
    path: str = Field(pattern=r"^/[^/\\]")


class Reason(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    words: Annotated[str, AfterValidator(clean_text), Field(min_length=1)]
    quote: Annotated[str | None, AfterValidator(clean_label)] = None
    """The words of the job post that the reason rests on."""
    link: ReasonLink | None = None
    """Where the person can do something about it."""


def years_in_words(years: float) -> str:
    return months_in_words(round(years * MONTHS_IN_YEAR))


def months_in_words(months: int) -> str:
    years, rest = divmod(months, MONTHS_IN_YEAR)
    parts = [_counted(years, "year")] if years else []
    if rest or not years:
        parts.append(_counted(rest, "month"))
    return " and ".join(parts)


def listed(names: Sequence[str], last: str = "and") -> str:
    *before, final = names
    return f"{', '.join(before)} {last} {final}" if before else final


def _counted(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"
