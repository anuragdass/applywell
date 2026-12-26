"""When two profile facts are the same thing."""

from collections.abc import Hashable

from applywell.schemas.career import Certification, Language, Link, Skill
from applywell.schemas.profile import FactValue
from applywell.services.comparable_text import comparison_key
from applywell.services.resume_text.cleaning import comparable_link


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
