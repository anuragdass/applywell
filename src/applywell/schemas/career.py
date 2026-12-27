"""The profile facts that a person's work and study give, one value per thing."""

import unicodedata
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)
from pydantic_core import PydanticCustomError

from applywell.schemas.profile_text import (
    NAME_MAX_LENGTH,
    SHORT_NAME_MAX_LENGTH,
    UNCLEANED_FACTOR,
    ProfileModel,
    clean_line,
)
from applywell.schemas.resume_facts import LinkKind, PartialDate
from applywell.schemas.resumes import LARGEST_TEXT_READ_BYTES

HIGHLIGHT_MAX_LENGTH = 2000
URL_MAX_LENGTH = 2000
# Far more points than one job of a real resume has.
HIGHLIGHTS_MAX_COUNT = 200
# No reading can give one job more text than it was given to read.
HIGHLIGHTS_MAX_CHARACTERS = LARGEST_TEXT_READ_BYTES


def _without_icons(text: str) -> str:
    # An icon font's glyph is decoration that a resume's text can carry, not part of a name.
    return "".join(character for character in text if unicodedata.category(character) != "Co")


def _require_letter_or_digit(text: str) -> str:
    if not any(unicodedata.category(character).startswith(("L", "N")) for character in text):
        raise ValueError("needs at least one letter or digit")
    return text


def _web_address(text: str) -> str:
    address = clean_line(text)
    if any(character.isspace() for character in address):
        raise ValueError("has a space in it")
    full = address if "://" in address else f"https://{address}"
    parts = urlsplit(full)
    # Reading the port refuses "javascript:x" and its like, which only look like a host.
    _ = parts.port
    if parts.scheme not in ("http", "https") or parts.username is not None:
        raise ValueError("is not a web address")
    host = parts.hostname or ""
    if "." not in host or not all(host.split(".")):
        raise ValueError("is not a web address")
    return full


def _require_dates_in_order(start: PartialDate | None, end: PartialDate | None) -> None:
    if start and end and start.is_later_than(end):
        raise ValueError("ends before it starts")


def _require_few_enough_points(points: object) -> object:
    """Before the points are cleaned, so that far too much of them costs no cleaning."""
    if not isinstance(points, list | tuple):
        return points
    if len(points) > HIGHLIGHTS_MAX_COUNT:
        raise PydanticCustomError("too_many_points", "has too many points")
    typed = sum(len(point) for point in points if isinstance(point, str))
    if typed > HIGHLIGHTS_MAX_CHARACTERS * UNCLEANED_FACTOR:
        raise PydanticCustomError("points_too_long", "has too much text in its points")
    return points


def _require_short_enough_points(points: tuple[str, ...]) -> tuple[str, ...]:
    if sum(map(len, points)) > HIGHLIGHTS_MAX_CHARACTERS:
        raise PydanticCustomError("points_too_long", "has too much text in its points")
    return points


type CareerName = Annotated[
    str,
    StringConstraints(max_length=NAME_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(_without_icons),
    AfterValidator(clean_line),
    AfterValidator(_require_letter_or_digit),
    Field(max_length=NAME_MAX_LENGTH),
]
type CareerShortName = Annotated[
    str,
    StringConstraints(max_length=SHORT_NAME_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(_without_icons),
    AfterValidator(clean_line),
    AfterValidator(_require_letter_or_digit),
    Field(max_length=SHORT_NAME_MAX_LENGTH),
]
type Highlight = Annotated[
    str,
    StringConstraints(max_length=HIGHLIGHT_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(_without_icons),
    AfterValidator(clean_line),
    AfterValidator(_require_letter_or_digit),
    Field(max_length=HIGHLIGHT_MAX_LENGTH),
]
type Highlights = Annotated[
    tuple[Highlight, ...],
    BeforeValidator(_require_few_enough_points),
    AfterValidator(_require_short_enough_points),
]
type WebAddress = Annotated[
    str,
    StringConstraints(max_length=URL_MAX_LENGTH),
    AfterValidator(_web_address),
    Field(max_length=URL_MAX_LENGTH),
]


class Job(ProfileModel):
    kind: Literal["job"] = "job"
    employer: CareerName | None = Field(default=None, repr=False)
    title: CareerName | None = Field(default=None, repr=False)
    location: CareerShortName | None = Field(default=None, repr=False)
    start: PartialDate | None = Field(default=None, repr=False)
    end: PartialDate | None = Field(default=None, repr=False)
    current: StrictBool = False
    highlights: Highlights = Field(default=(), repr=False)

    @model_validator(mode="after")
    def require_a_name(self) -> Self:
        if not (self.employer or self.title):
            raise ValueError("needs an employer or a title")
        return self

    @model_validator(mode="after")
    def require_a_possible_period(self) -> Self:
        _require_dates_in_order(self.start, self.end)
        if self.current and self.end:
            raise ValueError("is current and has ended")
        return self


class Education(ProfileModel):
    kind: Literal["education"] = "education"
    institution: CareerName | None = Field(default=None, repr=False)
    degree: CareerName | None = Field(default=None, repr=False)
    field: CareerName | None = Field(default=None, repr=False)
    start: PartialDate | None = Field(default=None, repr=False)
    end: PartialDate | None = Field(default=None, repr=False)
    result: CareerShortName | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def require_a_name(self) -> Self:
        if not (self.institution or self.degree or self.field):
            raise ValueError("needs an institution, a degree or a field")
        return self

    @model_validator(mode="after")
    def require_a_possible_period(self) -> Self:
        _require_dates_in_order(self.start, self.end)
        return self


class Skill(ProfileModel):
    kind: Literal["skill"] = "skill"
    name: CareerShortName = Field(repr=False)


class Certification(ProfileModel):
    kind: Literal["certification"] = "certification"
    name: CareerName = Field(repr=False)


class Language(ProfileModel):
    kind: Literal["language"] = "language"
    name: CareerShortName = Field(repr=False)


class Link(ProfileModel):
    kind: Literal["link"] = "link"
    link_kind: LinkKind
    url: WebAddress = Field(repr=False)


type CareerValue = Job | Education | Skill | Certification | Language | Link

CAREER_KINDS: Final = ("job", "education", "skill", "certification", "language", "link")
