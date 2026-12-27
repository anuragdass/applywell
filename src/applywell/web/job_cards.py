from datetime import date, datetime
from typing import Annotated, Final, Literal, Self
from uuid import UUID
from zlib import crc32

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from applywell.schemas.job_decisions import JobState
from applywell.schemas.jobs import HttpsUrl, Workplace
from applywell.web.hidden_characters import OutsideLabel, OutsideLines
from applywell.web.reason import Reason

type CompanyColour = Literal["clay", "moss", "plum", "lagoon", "sand"]

COMPANY_COLOURS: Final[tuple[CompanyColour, ...]] = ("clay", "moss", "plum", "lagoon", "sand")
WORKPLACE_WORDS: Final[dict[Workplace, str]] = {
    "remote": "Remote",
    "hybrid": "Some days in the office",
    "onsite": "In the office",
}
DAYS_IN_A_WEEK = 7
DAYS_IN_A_MONTH = 30
DAYS_IN_A_YEAR = 365


AppPath = Annotated[str, StringConstraints(pattern=r"^/([^/\\]|$)")]


class PublishedDay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    day: date
    date_words: str = Field(min_length=1)
    age_words: str | None

    @classmethod
    def seen_from(cls, now: datetime, published_at: datetime) -> Self:
        day = _day_seen_from(now, published_at)
        age = (now.date() - day).days
        return cls(
            day=day,
            date_words=_date_in_words(day, now.year),
            age_words=_age_in_words(age) if age >= 0 else None,
        )


class OtherPlace(BaseModel):
    """Another posting of the same job, on a page of its own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    places: OutsideLines
    path: AppPath
    chosen: bool


class JobCard(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    title: OutsideLabel
    company: OutsideLabel
    places: OutsideLines
    other_places: tuple[OtherPlace, ...] = ()
    place_unclear: bool
    workplace: Workplace | None
    published: PublishedDay | None
    url: HttpsUrl
    reasons_for: tuple[Reason, ...]
    reasons_against: tuple[Reason, ...]
    state: JobState
    decision_path: AppPath

    @property
    def element_id(self) -> str:
        return f"job-{self.id}"

    @property
    def shown_title(self) -> str:
        return self.title or "Job without a title"

    @property
    def spoken_name(self) -> str:
        return f"{self.shown_title} at {self.company}" if self.company else self.shown_title

    @property
    def workplace_words(self) -> str | None:
        return WORKPLACE_WORDS[self.workplace] if self.workplace else None


class ListWords(BaseModel):
    """How one kind of list is spoken of."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    none: str
    one: str
    many: str
    further: str
    rest: str
    first: str
    more: str
    back: str


_BY_FIT: Final = {
    "further": "These are further down the list.",
    "rest": "more",
    "first": "best",
    "more": "Show more jobs",
    "back": "Back to the best fits",
}
_BY_DATE: Final = {
    "further": "These are older jobs.",
    "rest": "older",
    "first": "newest",
    "more": "Show older jobs",
    "back": "Back to the newest jobs",
}
_FOR_YOU: Final = {"none": "Jobs for you", "one": "job for you", "many": "jobs for you"}
BEST_JOBS: Final = ListWords(**_FOR_YOU, **_BY_FIT)
NEWEST_JOBS: Final = ListWords(**_FOR_YOU, **_BY_DATE)
OPEN_JOBS: Final = ListWords(none="Open jobs", one="open job", many="open jobs", **_BY_DATE)
UNFIT_JOBS: Final = ListWords(
    none="Jobs that ask for more",
    one="job that asks for more",
    many="jobs that ask for more",
    further="These are further down the list.",
    rest="more",
    first="first",
    more="Show more jobs",
    back="Back to the start of the list",
)


class JobList(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[JobCard, ...]
    total: int = Field(ge=0)
    older_path: AppPath | None = None
    newest_path: AppPath | None = None
    words: ListWords = NEWEST_JOBS

    @model_validator(mode="after")
    def rest_can_be_reached(self) -> Self:
        if self.total < len(self.jobs):
            raise ValueError("The total is smaller than the number of jobs shown")
        hidden = self.total - len(self.jobs)
        if self.older_path is not None and not (self.jobs and hidden):
            raise ValueError("A link to older jobs needs jobs shown and more of them left")
        if self.newest_path is None and hidden and self.older_path is None:
            raise ValueError("The first page leads to the jobs it does not show")
        return self


def company_initial(company: str) -> str | None:
    return next((letter.upper()[0] for letter in company if letter.isalnum()), None)


def company_colour(company: str) -> CompanyColour:
    return COMPANY_COLOURS[crc32(company.casefold().encode()) % len(COMPANY_COLOURS)]


def _day_seen_from(now: datetime, moment: datetime) -> date:
    try:
        return moment.astimezone(now.tzinfo).date()
    except OverflowError:
        # The last day Python knows has no next day in a zone further east.
        return moment.date()


def _date_in_words(day: date, this_year: int) -> str:
    words = f"{day.day} {day:%B}"
    return words if day.year == this_year else f"{words} {day.year}"


def _age_in_words(days: int) -> str:
    if days == 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 2 * DAYS_IN_A_WEEK:
        return f"{days} days ago"
    if days < 2 * DAYS_IN_A_MONTH:
        return f"{days // DAYS_IN_A_WEEK} weeks ago"
    if days < 2 * DAYS_IN_A_YEAR:
        return f"{days // DAYS_IN_A_MONTH} months ago"
    return f"{days // DAYS_IN_A_YEAR} years ago"
