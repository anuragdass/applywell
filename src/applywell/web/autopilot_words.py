"""What the pages say about autopilot."""

from dataclasses import dataclass

from applywell import PRODUCT_NAME
from applywell.schemas.autopilot import AutopilotState


@dataclass(frozen=True)
class AutopilotSummary:
    sentence: str
    link: str


def summary_of(state: AutopilotState) -> AutopilotSummary:
    if state.autopilot is not None and state.autopilot.turned_on:
        most = state.autopilot.per_day
        amount = "1 application" if most == 1 else f"{most} applications"
        return AutopilotSummary(
            f"Autopilot is on. It sends up to {amount} a day without asking you first.",
            "Change or turn off autopilot",
        )
    if state.is_earned:
        return AutopilotSummary(
            f"Autopilot is off. {PRODUCT_NAME} can choose jobs and send applications without "
            "asking you first.",
            "Set up autopilot",
        )
    needed = "1 application" if state.needed == 1 else f"{state.needed} applications"
    return AutopilotSummary(
        f"You can turn autopilot on once {needed} that you approved yourself "
        f"{'has' if state.needed == 1 else 'have'} been sent. So far: {state.approved}.",
        "What autopilot does",
    )
