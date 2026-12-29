"""When two profile facts are the same thing."""

from collections.abc import Hashable, Sequence
from typing import Final

from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import FactValue
from applywell.services.comparable_text import comparison_key
from applywell.services.resume_text.cleaning import comparable_link

# One job can hold a resume's worth of text, so the values a fact had are not kept without end.
FORMER_VALUES_MAX: Final = 10


def is_known_by_name(value: FactValue) -> bool:
    """Its name or address says which thing it is. Two jobs that read alike can be two."""
    return isinstance(value, Skill | Certification | Language | Achievement | Link)


def repeat_key(value: FactValue) -> Hashable:
    """A name or an address however it is spelled; anything else only as a whole."""
    match value:
        case Skill() | Certification() | Language() | Achievement():
            return value.kind, comparison_key(value.name)
        case Link():
            # A path can tell two addresses apart by letter case alone.
            return value.kind, comparable_link(value.url)
        case Education():
            # A resume does not say its level, so the same course in it is no other one.
            return value.model_copy(update={"level": None})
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


def may_be_the_same(value: FactValue, other: FactValue) -> bool:
    """A job or a course that reads differently can still be the other one."""
    match value, other:
        case Job(), Job():
            named = _compared((value.employer, other.employer), (value.title, other.title))
            same_time = value.current == other.current and _same_known_period(value, other)
            return any(named) and (all(named) or same_time)
        case Education(), Education():
            place = _compared((value.institution, other.institution))
            studied = _compared((value.degree, other.degree), (value.field, other.field))
            # A reading can cut the subject off the degree in one place and not in the next.
            in_one = _compared((_studies(value), _studies(other)))
            by_name = all(place) and (any(in_one) or (any(studied) if studied else bool(place)))
            return by_name or (_same_known_period(value, other) and any((*place, *studied)))
        case _:
            return False


def _same_known_period(one: Job | Education, other: Job | Education) -> bool:
    return bool(one.start or one.end) and (one.start, one.end) == (other.start, other.end)


def _studies(course: Education) -> str:
    return " ".join(filter(None, (course.degree, course.field)))


def _compared(*pairs: tuple[str | None, str | None]) -> list[bool]:
    """Whether the two agree, for each part that both of them have."""
    return [comparison_key(one) == comparison_key(two) for one, two in pairs if one and two]
