import asyncio
import random
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from datetime import time as clock_time
from typing import Final

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import UnreadableMarkupError, html_to_text
from applywell.clients.job_feed import (
    Asked,
    BoardRefusedError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobNotFoundError,
    ResponseLimits,
    fetch_feed,
    listing_limits,
    rejection_reason,
    require_board_name,
)
from applywell.config import Settings
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import BoardListing, HttpsUrl, JobPosting, RejectedPosting, Workplace
from applywell.schemas.profile import Market
from applywell.schemas.workday import (
    WorkdayBoardName,
    WorkdayFacet,
    WorkdayJob,
    WorkdayListed,
    WorkdayPage,
    WorkdayPosting,
)

_JOBS_PER_PAGE: Final = 20
"""The most that a site gives at once."""
_COUNTRY_IDS: Final[Mapping[Market, str]] = {
    "india": "c4f78be1a8f14da0ab49ce1162348a5e",
    "us": "bc33aa3152ec42d4995f4791a106ed09",
}
"""The same at every employer."""
_BOARD_NAME: TypeAdapter[str] = TypeAdapter(
    WorkdayBoardName, config=ConfigDict(hide_input_in_errors=True)
)
_URL: TypeAdapter[HttpsUrl] = TypeAdapter(HttpsUrl, config=ConfigDict(hide_input_in_errors=True))
_WORKPLACES: Final[Mapping[str, Workplace]] = {
    "remote": "remote",
    "fully remote": "remote",
    "hybrid": "hybrid",
    "on-site": "onsite",
    "onsite": "onsite",
    "on site": "onsite",
}


def require_workday_board_name(name: str) -> None:
    require_board_name(
        name, rule=_BOARD_NAME, allowed="letters, digits, - or _ on each side of a /"
    )


class WorkdayClient:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def list_jobs(
        self, board: JobBoardAddress, known: Mapping[str, JobPosting]
    ) -> BoardListing:
        """The text of each job is a request of its own. So those in `known` are not read again
        while their address stays the same, and the rest is read as far as the time allows."""
        require_workday_board_name(board.name)
        visit = _Visit(self._http, self._settings, board)
        listed, rejected = await visit.list_paths()
        return await _read_jobs(visit, listed, rejected, known, self._settings)


@dataclass(slots=True)
class _Findings:
    postings: dict[str, JobPosting]
    rejected: list[RejectedPosting]


async def _read_jobs(
    visit: _Visit,
    listed: Mapping[str, str],
    rejected: Sequence[RejectedPosting],
    known: Mapping[str, JobPosting],
    settings: Settings,
) -> BoardListing:
    found = _Findings(dict(known), list(rejected))
    unread = {
        job_id: path
        for job_id, path in listed.items()
        if job_id not in known or known[job_id].url != visit.page_of(path)
    }
    # A job only counts as closed when its own page says so: a list moves while it is read.
    unlisted = [job_id for job_id in known if job_id not in listed]
    to_check = {
        job_id: visit.path_of(known[job_id]) for job_id in random.sample(unlisted, k=len(unlisted))
    }
    ends = time.monotonic() + settings.workday_details_seconds
    unfinished = False
    for job_id, path in (*unread.items(), *to_check.items()):
        if time.monotonic() >= ends:
            unfinished = job_id in unread
            break
        try:
            await _read_job(visit, job_id, path, found)
        except BoardRefusedError:
            break
        except BoardUnavailableError:
            unfinished = True
            break
    return BoardListing(
        postings=tuple(found.postings.values()),
        rejected=tuple(found.rejected),
        unfinished=unfinished,
    )


async def _read_job(visit: _Visit, job_id: str, path: str, found: _Findings) -> None:
    try:
        body = await visit.read_job(path)
        posting = await asyncio.to_thread(visit.parse_job, job_id, path, body)
    except JobNotFoundError:
        found.postings.pop(job_id, None)
    except FeedResponseInvalidError:
        found.rejected.append(
            RejectedPosting(external_id=job_id, reason="the page of the job could not be read")
        )
    except (ValidationError, UnreadableMarkupError) as error:
        found.rejected.append(RejectedPosting(external_id=job_id, reason=rejection_reason(error)))
    else:
        found.postings[job_id] = posting


@dataclass(slots=True)
class _Visit:
    """One reading of a career site, a request at a time."""

    http: httpx2.AsyncClient
    settings: Settings
    board: JobBoardAddress
    _asked_before: bool = field(default=False, init=False)

    @property
    def _host(self) -> str:
        return f"https://{self._tenant}.{self.board.region}.myworkdayjobs.com"

    @property
    def _tenant(self) -> str:
        return self.board.name.partition("/")[0]

    @property
    def _site(self) -> str:
        return self.board.name.partition("/")[2]

    @property
    def _feed(self) -> str:
        return f"{self._host}/wday/cxs/{self.board.name}"

    def page_of(self, path: str) -> HttpsUrl:
        return _URL.validate_python(f"{self._host}/{self._site}{path}")

    def path_of(self, posting: JobPosting) -> str:
        return str(posting.url).removeprefix(f"{self._host}/{self._site}")

    async def list_paths(self) -> tuple[dict[str, str], list[RejectedPosting]]:
        """By the id of each job, the newest first."""
        page = await self._list_page(0, {})
        filters = _countries(page.facets)
        if filters:
            page = await self._list_page(0, filters)
        wanted = min(page.total, self.settings.workday_jobs_per_company)
        paths: dict[str, str] = {}
        rejected: list[RejectedPosting] = []
        _collect_paths(page, paths, rejected)
        for offset in range(_JOBS_PER_PAGE, wanted, _JOBS_PER_PAGE):
            page = await self._list_page(offset, filters)
            _collect_paths(page, paths, rejected)
        return paths, rejected

    async def _list_page(self, offset: int, filters: Mapping[str, Sequence[str]]) -> WorkdayPage:
        query: JsonValue = {
            "appliedFacets": {name: list(values) for name, values in filters.items()},
            "limit": _JOBS_PER_PAGE,
            "offset": offset,
            "searchText": "",
        }
        body = await self._ask(
            Asked(f"{self._feed}/jobs", query=query), listing_limits(self.settings)
        )
        try:
            return WorkdayPage.model_validate_json(body)
        except ValidationError as error:
            raise FeedResponseInvalidError("the response is not a Workday job list") from error

    async def read_job(self, path: str) -> bytes:
        return await self._ask(
            Asked(f"{self._feed}{path}"),
            ResponseLimits(
                self.settings.feed_timeout_seconds,
                self.settings.application_form_max_response_bytes,
            ),
            not_found=JobNotFoundError("the job does not exist or is closed"),
        )

    def parse_job(self, job_id: str, path: str, body: bytes) -> JobPosting:
        job = WorkdayJob.model_validate_json(body).posting
        if not (job.posted and job.can_apply):
            raise JobNotFoundError("the job is closed")
        return JobPosting(
            platform="workday",
            board=self.board.name,
            external_id=job_id,
            company=None,
            title=job.title,
            locations=tuple(dict.fromkeys(_locations(job))),
            workplace=_WORKPLACES.get((job.remote_type or "").strip().casefold()),
            description=html_to_text(job.description),
            url=self.page_of(path),
            published_at=job.start_date
            and datetime.combine(job.start_date, clock_time.min, tzinfo=UTC),
            updated_at=None,
        )

    async def _ask(
        self, asked: Asked, limits: ResponseLimits, not_found: JobNotFoundError | None = None
    ) -> bytes:
        if self._asked_before:
            await asyncio.sleep(self.settings.workday_pause_seconds)
        self._asked_before = True
        return await fetch_feed(self.http, asked, limits=limits, not_found=not_found)


def _countries(facets: Sequence[WorkdayFacet]) -> dict[str, tuple[str, ...]]:
    """The filter for the countries that jobs are looked for in, which each employer names its
    own way. Empty where the site has none."""
    chosen: dict[str, list[str]] = {}
    for parameter, value in _values(facets, None):
        if parameter and value in _COUNTRY_IDS.values():
            chosen.setdefault(parameter, []).append(value)
    return {name: tuple(values) for name, values in list(chosen.items())[:1]}


def _values(
    facets: Sequence[WorkdayFacet], parameter: str | None
) -> Iterator[tuple[str | None, str]]:
    for facet in facets:
        if facet.id:
            yield parameter, facet.id
        yield from _values(facet.values, facet.parameter or parameter)


def _collect_paths(
    page: WorkdayPage, paths: dict[str, str], rejected: list[RejectedPosting]
) -> None:
    for item in page.postings:
        try:
            path = WorkdayListed.model_validate(item).path
        except ValidationError as error:
            rejected.append(RejectedPosting(external_id=None, reason=rejection_reason(error)))
            continue
        paths.setdefault(_job_id(path), path)


def _job_id(path: str) -> str:
    """The end of the address stays the same when the title or the place changes."""
    return path.rpartition("/")[2].rpartition("_")[2]


def _locations(job: WorkdayPosting) -> Iterator[str]:
    """The country belongs to the first place only. The feed does not name it for the others."""
    country = job.country.name.strip() if job.country else ""
    first = (job.location or "").strip()
    if country.casefold() not in first.casefold():
        first = ", ".join(filter(None, (first, country)))
    yield from filter(None, (first, *(place.strip() for place in job.additional_locations)))
