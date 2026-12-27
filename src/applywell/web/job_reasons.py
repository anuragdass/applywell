"""Why a job fits a person and why it may not, in words."""

from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from applywell.schemas.job_fit import JobFit, YearsAsked
from applywell.web.hidden_characters import clean_label, clean_text

SKILLS_NAMED_AT_MOST: Final = 10
MONTHS_IN_YEAR: Final = 12


class Reason(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    words: Annotated[str, AfterValidator(clean_text), Field(min_length=1)]
    quote: Annotated[str | None, AfterValidator(clean_label)] = None
    """The words of the job post that the reason rests on."""


def reasons_for(fit: JobFit) -> tuple[Reason, ...]:
    reasons: list[Reason] = []
    if fit.role is not None:
        reasons.append(Reason(words=f"The title fits a role you prefer: {fit.role}"))
    if fit.skills:
        reasons.append(Reason(words=_skills_in_words(fit.skills)))
    if fit.years is not None and fit.years.comparison == "met":
        reasons.append(Reason(words=_years_met(fit.years), quote=fit.years.evidence))
    return tuple(reasons)


def reasons_against(fit: JobFit) -> tuple[Reason, ...]:
    if fit.years_unclear:
        return (Reason(words="It is not clear how much experience the job asks for"),)
    if fit.years is None or fit.years.comparison == "met":
        return ()
    asked = f"Asks for {_time_in_words(_months_asked(fit.years))} of experience"
    if fit.years.comparison == "unknown":
        words = f"{asked}, and your profile does not show whether you have that"
    else:
        at_most = "" if fit.years.worked_exactly else "at most "
        worked = _time_in_words(fit.years.months_worked)
        words = f"{asked}, and the jobs in your profile add up to {at_most}{worked}"
    return (Reason(words=words, quote=fit.years.evidence),)


def _skills_in_words(skills: tuple[str, ...]) -> str:
    if len(skills) == 1:
        return f"Names 1 of your skills: {skills[0]}"
    shown = skills[:SKILLS_NAMED_AT_MOST]
    left = len(skills) - len(shown)
    listed = f"{', '.join(shown)} and {left} more" if left else _joined(shown)
    return f"Names {len(skills)} of your skills: {listed}"


def _joined(names: tuple[str, ...]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _years_met(asked: YearsAsked) -> str:
    if not asked.minimum_years:
        return "Takes people without experience"
    at_least = "" if asked.worked_exactly else "at least "
    return (
        f"Asks for {_time_in_words(_months_asked(asked))} of experience, and the jobs in your "
        f"profile add up to {at_least}{_time_in_words(asked.months_worked)}"
    )


def _months_asked(asked: YearsAsked) -> int:
    return round(asked.minimum_years * MONTHS_IN_YEAR)


def _time_in_words(months: int) -> str:
    years, rest = divmod(months, MONTHS_IN_YEAR)
    parts = [_counted(years, "year")] if years else []
    if rest or not years:
        parts.append(_counted(rest, "month"))
    return " and ".join(parts)


def _counted(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"
