from typing import Literal

from pydantic import BaseModel, ConfigDict

type Decision = Literal["apply", "skip"]
type DecisionAction = Decision | Literal["undo"]
type JobState = Literal["undecided", "will_apply", "skipped", "closed", "applied"]


class DecisionForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    decision: DecisionAction
    alone: bool = False
    """Whether the job has a page to itself."""
