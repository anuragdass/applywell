from enum import StrEnum
from typing import Final

from starlette.requests import Request

from applywell.web.setup_steps import SetupStep


class Journey(StrEnum):
    """Why a person is on a step: their first setup, or a change from their profile."""

    SETUP = "/setup"
    PROFILE = "/profile"

    def path_of(self, step: SetupStep) -> str:
        return f"{self}/{step.key}"

    def skip_path_of(self, step: SetupStep) -> str | None:
        return f"{self.path_of(step)}/skip" if self is Journey.SETUP else None

    def path_after_saving(self, step: SetupStep) -> str:
        return saying_saved(self, step) if self is Journey.PROFILE else self


def saying_saved(path: str, step: SetupStep) -> str:
    return f"{path}?saved={step.key}"


def journey_of(request: Request) -> Journey:
    changing = request.url.path.startswith(f"{Journey.PROFILE}/")
    return Journey.PROFILE if changing else Journey.SETUP


SETUP_PATH: Final = str(Journey.SETUP)
PROFILE_PATH: Final = str(Journey.PROFILE)
