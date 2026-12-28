import asyncio
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import ClassVar

import httpx2
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import UnreadableMarkupError
from applywell.clients.retry_after import retry_after_seconds
from applywell.config import Settings
from applywell.schemas.jobs import (
    REJECTION_REASON_LENGTH,
    BoardListing,
    ExternalId,
    FeedFailure,
    JobPosting,
    NumericId,
    RejectedPosting,
)

_SECONDS_PER_TURN = 0.05
# More threads would only share one interpreter lock, and the event loop would wait longer for it.
_reading_thread = ThreadPoolExecutor(1, thread_name_prefix="feed-reading")


class JobFeedError(Exception):
    code: ClassVar[FeedFailure]


class BoardNameInvalidError(JobFeedError):
    code = "board_name_invalid"


class BoardNotFoundError(JobFeedError):
    code = "board_not_found"


class BoardRefusedError(JobFeedError):
    """The site wants to see a person before it answers. That is respected, not worked around."""

    code = "board_refused"


class JobIdInvalidError(JobFeedError):
    code = "job_id_invalid"


class JobNotFoundError(JobFeedError):
    code = "job_not_found"


class BoardUnavailableError(JobFeedError):
    code = "board_unavailable"

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class FeedResponseInvalidError(JobFeedError):
    code = "response_invalid"


@dataclass(frozen=True, slots=True)
class ResponseLimits:
    seconds: float
    max_bytes: int


def listing_limits(settings: Settings) -> ResponseLimits:
    return ResponseLimits(settings.feed_timeout_seconds, settings.feed_max_response_bytes)


class _Identified(BaseModel):
    id: NumericId | ExternalId


def require_board_name(board: str, *, rule: TypeAdapter[str], allowed: str) -> None:
    try:
        rule.validate_python(board)
    except ValidationError as error:
        raise BoardNameInvalidError(f"a board name holds up to 100 {allowed}") from error


@dataclass(frozen=True, slots=True)
class Asked:
    url: str
    params: Mapping[str, str] = field(default_factory=dict)
    query: JsonValue = None
    """Sent along as JSON, to a site that takes a question in no other way."""


async def fetch_feed(
    http: httpx2.AsyncClient,
    asked: Asked,
    *,
    limits: ResponseLimits,
    not_found: JobFeedError | None = None,
) -> bytes:
    try:
        async with (
            asyncio.timeout(limits.seconds),
            http.stream(
                "GET" if asked.query is None else "POST",
                asked.url,
                params=asked.params,
                json=asked.query,
                follow_redirects=False,
                timeout=limits.seconds,
            ) as response,
        ):
            _require_success(response, not_found)
            _require_single_encoding(response)
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > limits.max_bytes:
                    raise FeedResponseInvalidError(f"the response exceeds {limits.max_bytes} bytes")
            return bytes(body)
    except (TimeoutError, httpx2.TimeoutException) as error:
        raise BoardUnavailableError("the job board did not answer in time") from error
    except httpx2.DecodingError as error:
        raise FeedResponseInvalidError("the response could not be decompressed") from error
    except httpx2.TransportError as error:
        raise BoardUnavailableError("the connection to the job board failed") from error


async def read_listing(
    body: bytes,
    listed_items: Callable[[bytes], Sequence[JsonValue]],
    parse: Callable[[JsonValue], JobPosting],
    *,
    max_postings: int,
) -> BoardListing:
    loop = asyncio.get_running_loop()
    items = await loop.run_in_executor(_reading_thread, listed_items, body)
    if len(items) > max_postings:
        raise FeedResponseInvalidError(f"the feed lists more than {max_postings} postings")
    waiting = iter(items)
    postings: dict[str, JobPosting] = {}
    rejected: list[RejectedPosting] = []
    # A thread cannot be stopped, so a cancelled reading ends only between two turns.
    while await loop.run_in_executor(
        _reading_thread, _parse_for_a_turn, waiting, parse, postings, rejected
    ):
        pass
    return BoardListing(postings=tuple(postings.values()), rejected=tuple(rejected))


def _parse_for_a_turn(
    waiting: Iterator[JsonValue],
    parse: Callable[[JsonValue], JobPosting],
    postings: dict[str, JobPosting],
    rejected: list[RejectedPosting],
) -> bool:
    turn_ends = time.monotonic() + _SECONDS_PER_TURN
    for item in waiting:
        _collect(item, parse, postings, rejected)
        if time.monotonic() >= turn_ends:
            return True
    return False


def _collect(
    item: JsonValue,
    parse: Callable[[JsonValue], JobPosting],
    postings: dict[str, JobPosting],
    rejected: list[RejectedPosting],
) -> None:
    try:
        posting = parse(item)
    except (ValidationError, UnreadableMarkupError) as error:
        rejected.append(
            RejectedPosting(external_id=_identify(item), reason=rejection_reason(error))
        )
        return
    if posting.external_id in postings:
        rejected.append(
            RejectedPosting(
                external_id=posting.external_id, reason="the id repeats an earlier posting"
            )
        )
        return
    postings[posting.external_id] = posting


def _require_success(response: httpx2.Response, not_found: JobFeedError | None) -> None:
    status = response.status_code
    if status == httpx2.codes.OK:
        return
    if response.headers.get("cf-mitigated") == "challenge":
        raise BoardRefusedError("the job board asks for a security check")
    # Workday answers 422 for an employer it does not have.
    if status in {httpx2.codes.NOT_FOUND, httpx2.codes.UNPROCESSABLE_CONTENT}:
        raise not_found or BoardNotFoundError("the job board does not exist")
    if status == httpx2.codes.TOO_MANY_REQUESTS or httpx2.codes.is_server_error(status):
        raise BoardUnavailableError(
            f"the job board answered with status {status}",
            retry_after_seconds(response.headers.get("Retry-After")),
        )
    raise FeedResponseInvalidError(f"the job board answered with status {status}")


def _require_single_encoding(response: httpx2.Response) -> None:
    if len(response.headers.get_list("content-encoding", split_commas=True)) > 1:
        raise FeedResponseInvalidError("the response is encoded more than once")


def _identify(item: JsonValue) -> str | None:
    try:
        return str(_Identified.model_validate(item).id)
    except ValidationError:
        return None


def rejection_reason(
    error: ValidationError | UnreadableMarkupError, *, subject: str = "posting"
) -> str:
    if isinstance(error, UnreadableMarkupError):
        return f"content: {error}"
    problem = error.errors(include_url=False, include_input=False, include_context=False)[0]
    location = ".".join(str(part) for part in problem["loc"]) or subject
    return f"{location}: {problem['msg']}"[:REJECTION_REASON_LENGTH]
