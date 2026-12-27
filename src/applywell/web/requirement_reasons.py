"""What a job requires and how the profile answers it, in words. It never says that the person
lacks something, only what the profile shows."""

from collections.abc import Iterable, Mapping
from typing import Final
from urllib.parse import urlencode

from applywell.schemas.job_fit import ComparedRequirement, ReadRequirements
from applywell.schemas.requirement_fit import Standing
from applywell.schemas.requirements import Alternative, Requirement, RequirementKind, Strength
from applywell.web.career_page import ADD_PATH
from applywell.web.hidden_characters import clean_text
from applywell.web.reason import Reason, ReasonLink, listed, years_in_words

_ASKS: Final[Mapping[Strength, str]] = {
    "must": "Requires",
    "nice": "Would like",
    "unclear": "Mentions",
}
# What rules a job out comes first, and what is only wished for last.
_FIRST: Final[tuple[tuple[Strength, Standing], ...]] = tuple(
    (strength, standing)
    for strength in ("must", "unclear", "nice")
    for standing in ("short", "not_found", "unclear")
)
_ADDED_AS: Final[Mapping[RequirementKind, str]] = {
    "skill": "skill",
    "certificate": "certification",
    "language": "language",
}
# Often half a sentence, as "authorized to work in the US" is.
_SAID_IN_ITS_WORDS: Final = frozenset({"eligibility", "other"})
_PARTLY_READ: Final = "Not everything it asks for could be read, so look at the job post too"


def requirements_met(read: ReadRequirements) -> tuple[Reason, ...]:
    required = [one for one in read.compared if one.answered.requirement.strength == "must"]
    met = sum(one.answered.standing == "met" for one in required)
    if not met:
        return ()
    if len(required) == 1:
        return (Reason(words="Your profile shows the one thing it requires"),)
    of_all = f"all {met}" if met == len(required) else f"{met} of the {len(required)}"
    return (Reason(words=f"Your profile shows {of_all} things it requires"),)


def requirements_open(read: ReadRequirements) -> tuple[Reason, ...]:
    """Everything asked that the profile does not clearly meet, the weightiest first."""
    reasons = [
        _reason(one)
        for place in _FIRST
        for one in read.compared
        if (one.answered.requirement.strength, one.answered.standing) == place
    ]
    if read.partly_read:
        reasons.append(Reason(words=_PARTLY_READ))
    return tuple(reasons)


def _reason(one: ComparedRequirement) -> Reason:
    requirement = one.answered.requirement
    asks = f"{_ASKS[requirement.strength]} {_asked(requirement)}"
    return Reason(
        words=f"{asks}{_answer(one)}",
        quote=requirement.evidence,
        link=_addition(requirement) if one.answered.standing == "not_found" else None,
    )


def _asked(requirement: Requirement) -> str:
    names = [_alternative(one, requirement.kind) for one in requirement.any_of]
    if requirement.kind in _SAID_IN_ITS_WORDS:
        names = [f"“{name}”" for name in names]
    if requirement.others_accepted:
        names.append("something similar")
    return listed(names, "or")


def _alternative(asked: Alternative, kind: RequirementKind) -> str:
    name = clean_text(asked.name or "")
    if asked.years is None:
        return name
    years = years_in_words(asked.years)
    if not name:
        return f"{years} of experience"
    return f"{name} with {years} of experience" if kind == "education" else f"{years} of {name}"


def _answer(one: ComparedRequirement) -> str:
    match one.answered.standing:
        case "not_found":
            return ", which is not in your profile"
        case "short":
            return _shortfall(one)
        case _ if one.near:
            return f". Check it against {listed(_named(one.near))} in your profile"
        case _:
            return ". Check this one yourself"


def _shortfall(one: ComparedRequirement) -> str:
    answered = one.answered
    if answered.years_short is not None:
        asked = min(it.years for it in answered.requirement.any_of if it.years is not None)
        worked = years_in_words(asked - answered.years_short)
        return f", and the jobs in your profile add up to at most {worked}"
    if answered.requirement.kind == "education":
        return ", and the education in your profile is below that"
    return ", which does not fit what you answered about working there"


def _named(near: Iterable[str]) -> tuple[str, ...]:
    return tuple(f"“{name}”" for name in map(clean_text, near) if name)


def _addition(requirement: Requirement) -> ReasonLink | None:
    kind = _ADDED_AS.get(requirement.kind)
    if kind is None:
        return None
    names = [clean_text(one.name or "") for one in requirement.any_of]
    path = ADD_PATH.format(kind=kind)
    if len(names) > 1:
        return ReasonLink(words="Add the one you have", path=path)
    [name] = names
    return ReasonLink(
        words=f"Add {name} if you have it", path=f"{path}?{urlencode({'name': name})}"
    )
