"""Why a job fits a person and why it may not, in words."""

from typing import Final

from applywell.schemas.job_fit import ComparedRequirement, JobFit, YearsAsked
from applywell.web.reason import Reason, listed, months_in_words, years_in_words
from applywell.web.requirement_reasons import requirements_met, requirements_open

SKILLS_NAMED_AT_MOST: Final = 10


def reasons_for(fit: JobFit) -> tuple[Reason, ...]:
    reasons: list[Reason] = []
    if fit.role is not None:
        reasons.append(Reason(words=f"The title fits a role you prefer: {fit.role}"))
    if fit.skills:
        reasons.append(Reason(words=_skills_in_words(fit.skills)))
    if fit.years is not None and fit.years.comparison == "met":
        reasons.append(Reason(words=_years_met(fit.years), quote=fit.years.evidence))
    if fit.requirements is not None:
        reasons.extend(requirements_met(fit.requirements))
    return tuple(reasons)


def reasons_against(fit: JobFit) -> tuple[Reason, ...]:
    read = fit.requirements
    if read is None:
        return _years_open(fit)
    in_all = [one for one in read.compared if _asks_years_in_all(one)]
    if in_all and fit.years_unclear:
        return requirements_open(read)
    if in_all and fit.years is not None:
        # Said already, and with the time worked.
        others = tuple(one for one in read.compared if one not in in_all)
        read = read.model_copy(update={"compared": others})
    return (*_years_open(fit), *requirements_open(read))


def _asks_years_in_all(one: ComparedRequirement) -> bool:
    return one.answered.requirement.any_of[0].name is None


def _years_open(fit: JobFit) -> tuple[Reason, ...]:
    if fit.years_unclear:
        return (Reason(words="It is not clear how much experience the job asks for"),)
    if fit.years is None or fit.years.comparison == "met":
        return ()
    asked = f"Asks for {years_in_words(fit.years.minimum_years)} of experience"
    if fit.years.comparison == "unknown":
        words = f"{asked}, and your profile does not show whether you have that"
    else:
        at_most = "" if fit.years.worked_exactly else "at most "
        worked = months_in_words(fit.years.months_worked)
        words = f"{asked}, and the jobs in your profile add up to {at_most}{worked}"
    return (Reason(words=words, quote=fit.years.evidence),)


def _skills_in_words(skills: tuple[str, ...]) -> str:
    if len(skills) == 1:
        return f"Names 1 of your skills: {skills[0]}"
    shown = skills[:SKILLS_NAMED_AT_MOST]
    left = len(skills) - len(shown)
    named = f"{', '.join(shown)} and {left} more" if left else listed(shown)
    return f"Names {len(skills)} of your skills: {named}"


def _years_met(asked: YearsAsked) -> str:
    if not asked.minimum_years:
        return "Takes people without experience"
    at_least = "" if asked.worked_exactly else "at least "
    return (
        f"Asks for {years_in_words(asked.minimum_years)} of experience, and the jobs in your "
        f"profile add up to {at_least}{months_in_words(asked.months_worked)}"
    )
