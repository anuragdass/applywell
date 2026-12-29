"""What is said after something about an application was saved, or was not."""

from collections.abc import Mapping, Sequence
from typing import Final

from applywell.web.reason import listed

ANSWERED_BEFORE: Final = "answered_before"
PROFILE_CHANGED: Final = "profile_changed"
SAID: Final[Mapping[str, str]] = {
    "saved": "Your answers are saved.",
    "saved_only_here": "Your answers are saved. You are asked again for the next application "
    "where an answer names this employer or a day, may soon change, or adds your own words to a "
    "choice.",
    "nothing": "Nothing was filled in, so nothing was saved.",
    "settled": "Nothing was saved, because these answers can no longer be changed.",
    ANSWERED_BEFORE: "Nothing was saved, because this has been answered in the meantime. The "
    "answers are on this page.",
    PROFILE_CHANGED: "Nothing has been saved yet, because your profile has changed since this "
    "page was opened. Check your answers, then save them again.",
    "approve": "You have approved this application.",
    "withdraw": "This application is not sent until you approve it again.",
    "arrived": "Saved: this application has arrived.",
    "not_arrived": "Saved: this application has not arrived.",
    "by_hand": "Saved: you have applied yourself.",
    "not_by_hand": "Saved: you have not applied.",
    "fit": "Your resume is being fitted to this job.",
    "use": "The fitted resume goes with this application.",
    "uploaded": "The resume you uploaded goes with this application.",
    "changed": "Nothing was done, because this application has changed. Look at it again.",
}


def said_words(said: str | None, answered_before: Sequence[str] = ()) -> str | None:
    """On the page of the application, with the questions that were answered first elsewhere."""
    words = SAID.get(said) if said else None
    if not answered_before or said == ANSWERED_BEFORE:
        return words
    return " ".join(filter(None, (words, _kept_words(answered_before))))


def said_at_home(said: str | None, answered_before: Sequence[str] = ()) -> str | None:
    """On the first page, which already asks the next question."""
    if said != ANSWERED_BEFORE:
        return said_words(said, answered_before)
    named = _quoted(answered_before) if answered_before else "the question"
    return (
        f"Nothing was saved, because {named} had already been answered. To change the answer, "
        "open the application under Applications."
    )


def _kept_words(labels: Sequence[str]) -> str:
    if len(labels) == 1:
        return f"{_quoted(labels)} had already been answered, and that answer was kept."
    return f"{_quoted(labels)} had already been answered, and those answers were kept."


def _quoted(labels: Sequence[str]) -> str:
    return listed([f"“{label}”" for label in labels])
