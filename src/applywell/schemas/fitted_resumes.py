from typing import Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from applywell.schemas.tailoring import Tailoring

type FittingState = Literal[
    "asked", "to_check", "in_use", "nothing_to_change", "not_writable", "not_made"
]

FITTING_STATES: Final[tuple[FittingState, ...]] = get_args(FittingState.__value__)
SHOWN_STATES: Final[tuple[FittingState, ...]] = ("to_check", "in_use")


class FittedResume(BaseModel):
    """What became of the wish for a resume fitted to one job. None of it is sent unless in use."""

    model_config = ConfigDict(
        from_attributes=True, frozen=True, extra="forbid", hide_input_in_errors=True
    )

    state: FittingState
    made_from: str | None = None
    """Another one than that of the profile today means that it has to be made again."""
    tailoring: Tailoring | None = None

    @model_validator(mode="after")
    def _whole(self) -> Self:
        if (self.tailoring is not None) != (self.state in SHOWN_STATES):
            raise ValueError("only a fitted resume that can be shown has changes")
        if (self.made_from is None) != (self.state == "asked"):
            raise ValueError("what was made was made from something")
        return self
