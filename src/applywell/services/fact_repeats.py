"""When two profile facts are the same thing."""

from collections.abc import Hashable, Sequence
from typing import Final

from applywell.schemas.career import Certification, Language, Link, Skill
from applywell.schemas.profile import FactValue
from applywell.services.comparable_text import comparison_key
from applywell.services.resume_text.cleaning import comparable_link

# One job can hold a resume's worth of text, so the values a fact had are not kept without end.
FORMER_VALUES_MAX: Final = 10


def is_known_by_name(value: FactValue) -> bool:
    """Its name or address says which thing it is. Two jobs that read alike can be two."""
    return isinstance(value, Skill | Certification | Language | Link)


def repeat_key(value: FactValue) -> Hashable:
    """A name or an address however it is spelled; anything else only as a whole."""
    match value:
        case Skill() | Certification() | Language():
            return value.kind, comparison_key(value.name)
        case Link():
            # A path can tell two addresses apart by letter case alone.
            return value.kind, comparable_link(value.url)
        case _:
            return value


def values_to_remember(had: Sequence[FactValue]) -> tuple[FactValue, ...]:
    """Each once, of those given oldest first: the first of all and the newest.

    An unchanged resume still says the first, and a changed one most likely a recent one.
    """
    once = tuple({repeat_key(value): value for value in had}.values())
    if len(once) <= FORMER_VALUES_MAX:
        return once
    return (once[0], *once[1 - FORMER_VALUES_MAX :])
