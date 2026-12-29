"""The profile facts that a person's work and study give, one value per thing."""

import re
import unicodedata
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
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
# A publication with its title and authors, and not a page about it.
ACHIEVEMENT_MAX_LENGTH = 500
URL_MAX_LENGTH = 2000
# Far more points than one job of a real resume has.
HIGHLIGHTS_MAX_COUNT = 200
# No reading can give one job more text than it was given to read.
HIGHLIGHTS_MAX_CHARACTERS = LARGEST_TEXT_READ_BYTES
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)

type DegreeLevel = Literal[
    "high_school",
    "associate",
    "bachelor",
    "master",
    "mba",
    "phd",
    "other_doctorate",
    "none_of_these",
]
"""How far a degree goes. Another doctorate is one in medicine or law, for example. The last one is
also for a course that was not finished."""
_DOCTORATE_OF_ANY_KIND: Final = "doctorate"
type CareerRule = Literal["no_name", "ends_before_start", "current_and_ended"]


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
    full = address if _SCHEME.match(address) else f"https://{address}"
    parts = urlsplit(full)
    # Reading the port refuses "javascript:x" and its like, which only look like a host.
    _ = parts.port
    if parts.scheme not in ("http", "https") or parts.username is not None:
        raise ValueError("is not a web address")
    host = parts.hostname or ""
    if "." not in host or not all(host.split(".")):
        raise ValueError("is not a web address")
    return full


def _ends_before_it_starts(start: PartialDate | None, end: PartialDate | None) -> bool:
    return bool(start and end and start.is_later_than(end))


def _refuse_broken_rules(*rules: tuple[CareerRule, bool, str]) -> None:
    """One refusal that names every rule that is broken, not only the first of them."""
    broken = [(rule, reason) for rule, is_broken, reason in rules if is_broken]
    if broken:
        raise PydanticCustomError(
            "broken_rules",
            "{reasons}",
            {
                "reasons": " and ".join(reason for _, reason in broken),
                "rules": tuple(rule for rule, _ in broken),
            },
        )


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
type AchievementText = Annotated[
    str,
    StringConstraints(max_length=ACHIEVEMENT_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(_without_icons),
    AfterValidator(clean_line),
    AfterValidator(_require_letter_or_digit),
    Field(max_length=ACHIEVEMENT_MAX_LENGTH),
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
    def require_a_possible_job(self) -> Self:
        _refuse_broken_rules(
            ("no_name", not (self.employer or self.title), "needs an employer or a title"),
            (
                "ends_before_start",
                _ends_before_it_starts(self.start, self.end),
                "ends before it starts",
            ),
            (
                "current_and_ended",
                self.current and self.end is not None,
                "is current and has ended",
            ),
        )
        return self


class Education(ProfileModel):
    kind: Literal["education"] = "education"
    institution: CareerName | None = Field(default=None, repr=False)
    degree: CareerName | None = Field(default=None, repr=False)
    level: DegreeLevel | None = Field(default=None, repr=False)
    """Only ever from the person. None until they have said it."""
    field: CareerName | None = Field(default=None, repr=False)
    start: PartialDate | None = Field(default=None, repr=False)
    end: PartialDate | None = Field(default=None, repr=False)
    result: CareerShortName | None = Field(default=None, repr=False)

    @field_validator("level", mode="before")
    @classmethod
    def ask_again_which_doctorate(cls, level: object) -> object:
        """It was one choice with the Ph.D. before, and lists of employers tell them apart."""
        return None if level == _DOCTORATE_OF_ANY_KIND else level

    @property
    def degree_held(self) -> str | None:
        """Not the name of one that the person said they do not have."""
        return None if self.level == "none_of_these" else self.degree

    @model_validator(mode="after")
    def require_a_possible_course(self) -> Self:
        _refuse_broken_rules(
            (
                "no_name",
                not (self.institution or self.degree or self.field),
                "needs an institution, a degree or a field",
            ),
            (
                "ends_before_start",
                _ends_before_it_starts(self.start, self.end),
                "ends before it starts",
            ),
        )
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


class Achievement(ProfileModel):
    """An award, a publication or the like, in the person's own words."""

    kind: Literal["achievement"] = "achievement"
    name: AchievementText = Field(repr=False)


class Link(ProfileModel):
    kind: Literal["link"] = "link"
    link_kind: LinkKind
    url: WebAddress = Field(repr=False)


type CareerValue = Job | Education | Skill | Certification | Language | Achievement | Link

type CareerKind = Literal[
    "job", "education", "skill", "certification", "language", "achievement", "link"
]

CAREER_KINDS: Final[tuple[CareerKind, ...]] = (
    "job",
    "education",
    "skill",
    "certification",
    "language",
    "achievement",
    "link",
)


class _TypedForm(BaseModel):
    """A form as it was sent, before anything in it is checked."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class JobForm(_TypedForm):
    kind: Literal["job"] = "job"
    title: str = Field(default="", repr=False)
    employer: str = Field(default="", repr=False)
    location: str = Field(default="", repr=False)
    start_month: str = Field(default="", repr=False)
    start_year: str = Field(default="", repr=False)
    end_month: str = Field(default="", repr=False)
    end_year: str = Field(default="", repr=False)
    current: str = Field(default="", repr=False)
    highlights: str = Field(default="", repr=False)


class EducationForm(_TypedForm):
    kind: Literal["education"] = "education"
    institution: str = Field(default="", repr=False)
    degree: str = Field(default="", repr=False)
    level: str = Field(default="", repr=False)
    field: str = Field(default="", repr=False)
    start_month: str = Field(default="", repr=False)
    start_year: str = Field(default="", repr=False)
    end_month: str = Field(default="", repr=False)
    end_year: str = Field(default="", repr=False)
    result: str = Field(default="", repr=False)


class SkillForm(_TypedForm):
    kind: Literal["skill"] = "skill"
    name: str = Field(default="", repr=False)


class CertificationForm(_TypedForm):
    kind: Literal["certification"] = "certification"
    name: str = Field(default="", repr=False)


class LanguageForm(_TypedForm):
    kind: Literal["language"] = "language"
    name: str = Field(default="", repr=False)


class AchievementForm(_TypedForm):
    kind: Literal["achievement"] = "achievement"
    name: str = Field(default="", repr=False)


class LinkForm(_TypedForm):
    kind: Literal["link"] = "link"
    link_kind: str = Field(default="", repr=False)
    url: str = Field(default="", repr=False)


type CareerForm = Annotated[
    JobForm
    | EducationForm
    | SkillForm
    | CertificationForm
    | LanguageForm
    | AchievementForm
    | LinkForm,
    Field(discriminator="kind"),
]
