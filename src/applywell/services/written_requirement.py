"""How the model is told what a job asks for."""

from collections.abc import Mapping
from typing import Final

from applywell.schemas.requirements import Requirement, Strength

_ASKED_AS: Final[Mapping[Strength, str]] = {
    "must": "Required",
    "unclear": "Asked for",
    "nice": "Welcome",
    "used": "Used in the job",
}


def written_requirement(requirement: Requirement) -> str:
    names = " or ".join(
        " ".join(filter(None, (one.name, f"({one.years:g} years)" if one.years else None)))
        for one in requirement.any_of
    )
    return f"{_ASKED_AS[requirement.strength]}: {names}"
