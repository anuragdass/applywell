from typing import Annotated, Literal

from pydantic import (
    AnyUrl,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    UrlConstraints,
)

type Platform = Literal["greenhouse", "ashby", "lever"]
type Workplace = Literal["remote", "hybrid", "onsite"]
type FeedFailure = Literal[
    "board_name_invalid", "board_not_found", "board_unavailable", "response_invalid"
]

BoardName = Annotated[
    str,
    StringConstraints(
        pattern=r"^\.*[A-Za-z0-9_-]([A-Za-z0-9_. -]*[A-Za-z0-9_.-])?$", max_length=100
    ),
]
NumericId = Annotated[StrictInt, Field(ge=0, lt=2**63)]
HttpsUrl = Annotated[AnyUrl, UrlConstraints(allowed_schemes=["https"], max_length=2083)]

REJECTION_REASON_LENGTH = 150

_WITHOUT_NUL = r"^[^\x00]*$"
ExternalId = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=_WITHOUT_NUL)]
FeedText = Annotated[str, StringConstraints(pattern=_WITHOUT_NUL)]
FeedLabel = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, pattern=_WITHOUT_NUL)
]


class JobPosting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    platform: Platform
    board: BoardName
    external_id: ExternalId
    company: FeedLabel | None
    title: FeedLabel
    locations: tuple[FeedLabel, ...]
    workplace: Workplace | None
    description: FeedText
    url: HttpsUrl
    published_at: AwareDatetime | None
    updated_at: AwareDatetime | None


class RejectedPosting(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    external_id: ExternalId | None
    reason: str = Field(min_length=1, max_length=REJECTION_REASON_LENGTH)


class BoardListing(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    postings: tuple[JobPosting, ...]
    rejected: tuple[RejectedPosting, ...]
