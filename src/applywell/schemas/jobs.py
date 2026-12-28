from datetime import UTC, datetime
from typing import Annotated, Final, Literal, get_args

from pydantic import (
    AfterValidator,
    AnyUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    UrlConstraints,
)

from applywell.schemas.workday import WorkdayBoardName

type Platform = Literal["greenhouse", "ashby", "lever", "workday"]
APPLIED_BY_HAND: Final[frozenset[Platform]] = frozenset({"workday"})
"""Where every employer asks for an account of its own before it shows the form."""
type Workplace = Literal["remote", "hybrid", "onsite"]
WORKPLACES: Final[tuple[Workplace, ...]] = get_args(Workplace.__value__)
type FeedFailure = Literal[
    "board_name_invalid",
    "board_not_found",
    "board_refused",
    "board_unavailable",
    "job_id_invalid",
    "job_not_found",
    "response_invalid",
    "read_timed_out",
    "read_interrupted",
]

BoardName = Annotated[
    str,
    StringConstraints(
        pattern=r"^\.*[A-Za-z0-9_-]([A-Za-z0-9_. -]*[A-Za-z0-9_.-])?$",
        max_length=100,
    ),
]
BoardOfAnyPlatform = BoardName | WorkdayBoardName
NumericId = Annotated[StrictInt, Field(ge=0, lt=2**63)]
URL_MAX_LENGTH = 2083


def _short_enough_as_stored(url: AnyUrl) -> AnyUrl:
    # UrlConstraints measures the text as given; encoding can make what gets stored longer.
    if len(str(url)) > URL_MAX_LENGTH:
        raise ValueError(f"URL is longer than {URL_MAX_LENGTH} characters once encoded")
    return url


HttpsUrl = Annotated[
    AnyUrl,
    UrlConstraints(allowed_schemes=["https"], max_length=URL_MAX_LENGTH),
    AfterValidator(_short_enough_as_stored),
]

REJECTION_REASON_LENGTH = 150

_WITHOUT_NUL = r"^[^\x00]*$"
JobUuid = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")]
ExternalId = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=_WITHOUT_NUL)]
FeedText = Annotated[str, StringConstraints(max_length=500_000, pattern=_WITHOUT_NUL)]
FeedLabel = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=1000, pattern=_WITHOUT_NUL),
]
# A time zone can move the first and last days Python knows outside what it can read back.
FeedMoment = Annotated[
    AwareDatetime,
    Field(ge=datetime(1, 1, 2, tzinfo=UTC), le=datetime.max.replace(tzinfo=UTC)),
]


class JobPosting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    platform: Platform
    board: BoardOfAnyPlatform
    external_id: ExternalId
    company: FeedLabel | None
    title: FeedLabel
    locations: tuple[FeedLabel, ...] = Field(max_length=500)
    workplace: Workplace | None
    description: FeedText
    url: HttpsUrl
    published_at: FeedMoment | None
    updated_at: FeedMoment | None


class RejectedPosting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    external_id: ExternalId | None
    reason: str = Field(min_length=1, max_length=REJECTION_REASON_LENGTH)


class BoardListing(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    postings: tuple[JobPosting, ...]
    rejected: tuple[RejectedPosting, ...]
    unfinished: bool = False
    """Whether jobs are left that could not be read in time."""
