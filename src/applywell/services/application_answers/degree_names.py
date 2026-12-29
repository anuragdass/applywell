"""What a list of degrees that does not have the person's own words calls the same level."""

import tomllib
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from typing import Final

from pydantic import TypeAdapter

from applywell.schemas.career import DegreeLevel, Education

_LISTED: Final[TypeAdapter[Mapping[DegreeLevel, tuple[str, ...]]]] = TypeAdapter(
    Mapping[DegreeLevel, tuple[str, ...]]
)


def names_of_degree(study: Education) -> tuple[str, ...]:
    """The person's own words first, then the names of the level that they said it has. None where
    they said that it is no degree of any level, since a list would claim one."""
    if not study.degree or study.level == "none_of_these":
        return ()
    return (study.degree, *(_names_by_level()[study.level] if study.level else ()))


@cache
def _names_by_level() -> Mapping[DegreeLevel, tuple[str, ...]]:
    listed = files(__package__).joinpath("degree_levels.toml")
    return _LISTED.validate_python(tomllib.loads(listed.read_text(encoding="utf-8")))
