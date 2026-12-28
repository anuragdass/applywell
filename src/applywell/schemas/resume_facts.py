from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

type LinkKind = Literal["linkedin", "github", "portfolio", "other"]

Private = Annotated[str, Field(repr=False)]


class FactPart(StrEnum):
    FULL_NAME = "full_name"
    EMAIL = "email"
    PHONE = "phone"
    CITY = "city"
    COUNTRY = "country"
    LINK = "link"
    EMPLOYER = "employer"
    POSITION = "position"
    TITLE = "title"
    JOB_LOCATION = "job_location"
    DATES = "dates"
    HIGHLIGHT = "highlight"
    EDUCATION = "education"
    INSTITUTION = "institution"
    DEGREE = "degree"
    FIELD = "field"
    RESULT = "result"
    SKILL = "skill"
    CERTIFICATION = "certification"
    LANGUAGE = "language"
    ACHIEVEMENT = "achievement"


class DropReason(StrEnum):
    WRONG_PLACE = "wrong_place"
    VALUE_NOT_ON_LINES = "value_not_on_lines"
    NOTHING_TO_NAME_IT = "nothing_to_name_it"
    DATE_NOT_FOUND = "date_not_found"
    AMBIGUOUS_DATES = "ambiguous_dates"
    DATES_OUT_OF_ORDER = "dates_out_of_order"
    MORE_THAN_ONE_FACT = "more_than_one_fact"
    ALREADY_ANOTHER_FACT = "already_another_fact"
    WRONG_KIND = "wrong_kind"
    PRIVATE_DETAIL = "private_detail"
    UNATTACHED = "unattached"
    LIST_NOT_READ = "list_not_read"
    DOES_NOT_FIT_THE_PROFILE = "does_not_fit_the_profile"


class Doubt(StrEnum):
    """What is left open about a fact that was read. A doubt changes no value."""

    SEVERAL_DATES = "several_dates"
    DATE_NOT_READ = "date_not_read"
    DATES_FROM_EMPLOYER_LINE = "dates_from_employer_line"
    LINES_SHARED = "lines_shared"
    ANOTHER_EMPLOYER_BETWEEN = "another_employer_between"
    VALUE_ACROSS_LINES = "value_across_lines"
    BULLETS_BELOW_ENTRY = "bullets_below_entry"
    BULLETS_UNDER_A_HEADING = "bullets_under_a_heading"
    UNSURE_BULLET_END = "unsure_bullet_end"
    DATES_NOT_AS_COPIED = "dates_not_as_copied"
    MAY_NOT_BE_WHOLE = "may_not_be_whole"
    MAY_BE_A_LABEL = "may_be_a_label"
    EMPLOYER_MAY_INCLUDE_PLACE = "employer_may_include_place"
    LIKE_A_CONFIRMED_JOB = "like_a_confirmed_job"
    LIKE_A_CONFIRMED_COURSE = "like_a_confirmed_course"
    UNREADABLE_WORD = "unreadable_word"


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


FIRST_YEAR = 1950
LAST_YEAR = 2099


class PartialDate(Model):
    """A date as far as the resume writes it."""

    year: int = Field(ge=FIRST_YEAR, le=LAST_YEAR)
    month: int | None = Field(ge=1, le=12)

    def is_later_than(self, other: PartialDate) -> bool:
        """A month that is not written decides nothing."""
        if self.year != other.year:
            return self.year > other.year
        return self.month is not None and other.month is not None and self.month > other.month


class DroppedFact(Model):
    part: FactPart
    reason: DropReason


class UnusedLines(Model):
    """Lines of the resume that no kept fact uses, by number, and the line that heads them."""

    heading: PositiveInt | None
    numbers: tuple[PositiveInt, ...] = Field(min_length=1)


class Evidence(Model):
    """A piece of the resume text, exactly as written, and where it is."""

    text: Private
    start: int = Field(ge=0)
    end: int = Field(gt=0)


class Fact(Model):
    value: Private
    evidence: Evidence


class DoubtedFact(Fact):
    doubts: tuple[Doubt, ...] = ()


class Residence(Model):
    city: str | None = Field(repr=False)
    country: str | None = Field(repr=False)
    evidence: Evidence


class LinkFact(Model):
    kind: LinkKind
    url: Private
    evidence: Evidence


class PositionFact(Model):
    title: str | None = Field(repr=False)
    location: str | None = Field(repr=False)
    start: PartialDate | None = Field(repr=False)
    end: PartialDate | None = Field(repr=False)
    current: bool
    evidence: Evidence
    highlights: tuple[Fact, ...]
    doubts: tuple[Doubt, ...]


class EmploymentFact(Model):
    employer: str | None = Field(repr=False)
    employer_may_include_place: bool
    evidence: Evidence
    positions: tuple[PositionFact, ...]


class EducationFact(Model):
    institution: str | None = Field(repr=False)
    degree: str | None = Field(repr=False)
    field: str | None = Field(repr=False)
    start: PartialDate | None = Field(repr=False)
    end: PartialDate | None = Field(repr=False)
    result: str | None = Field(repr=False)
    evidence: Evidence
    doubts: tuple[Doubt, ...]


class CheckedResume(Model):
    """Only what the resume text proves. What could not be proven is counted in `dropped`."""

    full_name: Fact | None
    email: Fact | None
    phone: Fact | None
    residence: Residence | None
    links: tuple[LinkFact, ...]
    experience: tuple[EmploymentFact, ...]
    education: tuple[EducationFact, ...]
    skills: tuple[DoubtedFact, ...]
    certifications: tuple[Fact, ...]
    languages: tuple[Fact, ...]
    achievements: tuple[DoubtedFact, ...] = ()
    instructions_found: bool
    dropped: tuple[DroppedFact, ...]
    unused_lines: tuple[UnusedLines, ...] = ()
    # The text itself was copied by a model then, and only the person can say if it is right.
    from_pictures: bool = False

    @property
    def has_facts(self) -> bool:
        return any(
            (
                self.full_name,
                self.email,
                self.phone,
                self.residence,
                self.links,
                self.experience,
                self.education,
                self.skills,
                self.certifications,
                self.languages,
                self.achievements,
            )
        )
