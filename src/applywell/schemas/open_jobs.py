from datetime import timedelta
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from applywell.schemas.job_decisions import JobState
from applywell.schemas.job_fit import JobFit
from applywell.schemas.job_traits import AcceptedTraits
from applywell.schemas.jobs import FeedMoment, HttpsUrl, Workplace
from applywell.schemas.profile import Market

type JobView = Literal["matching", "unfit", "all"]
"""`unfit` holds the jobs that would match, but clearly go against the profile or a preference."""
type NewsView = Literal["matching", "all"]
type SkillSearchState = Literal["looking_up", "failed", "up_to_date"]
type WordSet = tuple[str, ...]


class Spelling(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    words: WordSet = Field(min_length=1, repr=False)
    not_right_after: WordSet = ()
    not_right_before: WordSet = ()


type Term = tuple[Spelling, ...]
type RoleTerms = tuple[Term, ...]


class WantedRole(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    name: str = Field(repr=False)
    terms: RoleTerms = Field(repr=False)


class SpellingGroup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spellings: tuple[str, ...] = Field(min_length=2)


class UsuallyEqualWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    words: tuple[str, str]
    different_jobs_beside: tuple[str, ...] = Field(min_length=1)
    says_who_it_serves_before: tuple[str, ...] = Field(min_length=1)
    levels: tuple[str, ...] = Field(min_length=1)


class EqualSpellings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group: tuple[SpellingGroup, ...] = Field(min_length=1)
    usually_equal: UsuallyEqualWords


class FitRule(BaseModel):
    """A posting fits by a title that fits a role, or by naming enough rare skills."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    roles: tuple[WantedRole, ...] = Field(repr=False)
    written_skill_of_position: dict[int, int] = Field(repr=False)
    enough: int = Field(ge=1)
    title_newer_by: timedelta
    skill_newer_by: timedelta
    skills_counted: int = Field(ge=0)
    asked_years_at_most: float | None = Field(ge=0, repr=False)


class JobFilter(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    markets: tuple[Market, ...] = Field(repr=False)
    avoided_companies: tuple[str, ...] = Field(default=(), repr=False)
    accepted: AcceptedTraits = Field(default=AcceptedTraits(), repr=False)
    """Only sorts out jobs that match, so it needs a rule for the fit."""
    fit: FitRule | None = None
    left_out: bool = False
    """The jobs that match and are left out, in place of those that are kept."""


type ListName = Literal["all_jobs", "fitting_jobs", "unfit_jobs"]


class OpenJobsPosition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    list_name: ListName
    ranked_at: FeedMoment
    job_id: UUID


class JobSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    id: UUID
    title: str
    company: str | None
    places: tuple[str, ...]
    place_unclear: bool
    workplace: Workplace | None
    published_at: AwareDatetime | None
    url: HttpsUrl
    by_hand_only: bool = False
    """Whether the person has to apply on the employer's own page."""


class JobCopy(BaseModel):
    """An open posting of a job, for the places it names."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    posting_id: UUID
    same_job_id: UUID
    places: tuple[str, ...]
    chosen: bool


class ListedJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    job: JobSummary
    same_job_id: UUID
    position: OpenJobsPosition


class ListMoment(BaseModel):
    """What a list could hold when it was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_at: AwareDatetime
    matched_at: AwareDatetime | None
    """The end of the last search by skills, which lists a posting later than its title does."""


class ListNews(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    new_jobs: int = Field(ge=0)
    skill_search: SkillSearchState
    profile_version: str


class OpenListing(BaseModel):
    """One page of a list, with how many jobs the whole list holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[ListedJob, ...]
    total: int = Field(ge=0)
    left_out: int = Field(ge=0)


class ShownJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    job: JobSummary
    other_places: tuple[JobCopy, ...] = ()
    fit: JobFit = JobFit()


class AccountJob(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    job: JobSummary
    state: JobState
    other_places: tuple[JobCopy, ...] = ()
    fit: JobFit = JobFit()


class OpenJobsPage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jobs: tuple[ShownJob, ...]
    total: int = Field(ge=0)
    left_out: int = Field(ge=0)
    by_skills: bool
    skill_search: SkillSearchState
    moment: ListMoment
    profile_version: str
    """Another one when the profile says something else that jobs are set against."""
    next_cursor: str | None
    view: JobView
    preferences_saved: bool
    companies_avoided: bool
    unknown_cities: tuple[str, ...] = Field(default=(), repr=False)
    """The preferred cities that keep all of them from being used."""
