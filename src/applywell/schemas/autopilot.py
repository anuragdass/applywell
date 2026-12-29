"""What the agent may do for a person without asking first."""

from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

MOST_MISSING: Final = 2

type ReadyOutcome = Literal["approved", "left_to_the_person", "still_waits", "prepared_again"]
"""What became of an application that was ready."""


class _AutopilotModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AutopilotRules(_AutopilotModel):
    per_day: int = Field(ge=1)
    may_miss: int = Field(ge=0, le=MOST_MISSING)
    """How many of the things a job demands the profile may leave open."""


class Autopilot(AutopilotRules):
    """The rules stay while it is turned off, for the next time."""

    turned_on: bool


class CompanyLimit(_AutopilotModel):
    applications: int = Field(ge=1)
    days: int = Field(ge=1)


class JobOffer(_AutopilotModel):
    """A job that can be applied to for a person."""

    company: str
    """The same for all jobs of a company, not a name to show."""
    room: int = Field(ge=0)
    """How many more applications the company may get."""


class AutopilotState(_AutopilotModel):
    autopilot: Autopilot | None
    """None until it was turned on for the first time."""
    approved: int = Field(ge=0)
    """The applications that the person approved themselves and that were sent."""
    needed: int = Field(ge=0)

    @property
    def is_earned(self) -> bool:
        return self.approved >= self.needed

    @property
    def is_on(self) -> bool:
        return self.autopilot is not None and self.autopilot.turned_on

    @property
    def can_be_set_up(self) -> bool:
        """Whoever has it on can change it, also when more is asked for since."""
        return self.is_earned or self.is_on
