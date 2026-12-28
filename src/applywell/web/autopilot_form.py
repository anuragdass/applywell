"""The choices a person makes when they turn autopilot on."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from pydantic import BaseModel

from applywell.schemas.autopilot import AutopilotRules, AutopilotState

_AMOUNTS: Final = (1, 2, 3, 5, 10, 20, 50, 100)
STRICTNESS: Final[Mapping[str, str]] = {
    "0": "Only if my profile shows everything the job demands",
    "1": "One thing it demands may be missing from my profile",
    "2": "Two things it demands may be missing from my profile",
}
CHOOSE_AMOUNT: Final = "Choose how many applications may be sent in a day."
CHOOSE_STRICTNESS: Final = "Choose how well a job has to fit."
CONFIRM: Final = "Tick this box if applications may be sent without you reading them first."


class AutopilotForm(BaseModel):
    per_day: str = ""
    may_miss: str = ""
    understood: str = ""


@dataclass(frozen=True)
class AutopilotFields:
    amounts: Mapping[str, str]
    per_day: str = ""
    may_miss: str = ""
    understood: bool = False
    errors: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def amounts_up_to(most: int) -> dict[str, str]:
    """As many as the installation sends for one person at the most."""
    amounts = sorted({amount for amount in _AMOUNTS if amount < most} | {most})
    return {str(one): f"{one} application{'' if one == 1 else 's'} a day" for one in amounts}


def saved_fields(state: AutopilotState, most: int) -> AutopilotFields:
    amounts = amounts_up_to(most)
    if state.autopilot is None:
        return AutopilotFields(amounts)
    return AutopilotFields(
        amounts,
        per_day=str(min(state.autopilot.per_day, most)),
        may_miss=str(state.autopilot.may_miss),
    )


def read_rules(
    form: AutopilotForm, state: AutopilotState, most: int
) -> AutopilotRules | AutopilotFields:
    """The fields with what is wrong in them, when something is."""
    amounts = amounts_up_to(most)
    understood = bool(form.understood)
    problems = {
        "per_day": None if form.per_day in amounts else CHOOSE_AMOUNT,
        "may_miss": None if form.may_miss in STRICTNESS else CHOOSE_STRICTNESS,
        "understood": None if understood or state.is_on else CONFIRM,
    }
    errors = {name: (problem,) for name, problem in problems.items() if problem}
    if errors:
        return AutopilotFields(amounts, form.per_day, form.may_miss, understood, errors)
    return AutopilotRules(per_day=int(form.per_day), may_miss=int(form.may_miss))
