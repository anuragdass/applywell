from hashlib import sha256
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
from applywell.web.days import ShownDay
from applywell.web.hidden_characters import OutsideLabel, OutsideLines
from applywell.web.reason import Reason

type CompanyColour = Literal["clay", "moss", "plum", "lagoon", "sand"]

COMPANY_COLOURS: Final[tuple[CompanyColour, ...]] = ("clay", "moss", "plum", "lagoon", "sand")
WORKPLACE_WORDS: Final[dict[Workplace, str]] = {
    "remote": "Remote",
    "hybrid": "Some days in the office",
    "onsite": "In the office",
}


AppPath = Annotated[str, StringConstraints(pattern=r"^/([^/\\]|$)")]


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
    published: ShownDay | None
    url: HttpsUrl
    reasons_for: tuple[Reason, ...]
    reasons_against: tuple[Reason, ...]
    state: JobState
    by_hand_only: bool = False
    decision_path: AppPath

    @property
    def element_id(self) -> str:
        return f"job-{self.id}"

    @property
    def reasons_version(self) -> str:
        """Another one when the profile speaks otherwise for or against the job."""
        reasons = self.model_dump_json(include={"reasons_for", "reasons_against"})
        return sha256(reasons.encode()).hexdigest()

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
    none="Jobs left out",
    one="job left out",
    many="jobs left out",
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
