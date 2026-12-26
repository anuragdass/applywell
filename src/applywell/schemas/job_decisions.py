from typing import Literal

type Decision = Literal["apply", "skip"]
type DecisionAction = Decision | Literal["undo"]
type JobState = Literal["undecided", "will_apply", "skipped", "closed"]
