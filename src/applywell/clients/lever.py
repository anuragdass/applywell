import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    Asked,
    FeedResponseInvalidError,
    JobIdInvalidError,
    JobNotFoundError,
    ResponseLimits,
    fetch_feed,
    listing_limits,
    read_listing,
    require_board_name,
)
from applywell.clients.lever_form import parse_application_form
from applywell.config import Settings
from applywell.schemas.application_forms import ApplicationForm
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import BoardListing, JobPosting, JobUuid, Workplace
from applywell.schemas.lever import (
    LeverCategories,
    LeverFeed,
    LeverList,
    LeverPosting,
    LeverRegion,
    LeverSiteName,
)

_HOSTS: dict[LeverRegion, str] = {"global": "api.lever.co", "eu": "api.eu.lever.co"}
_POSTINGS_URL = "https://{host}/v0/postings/{site}"
_PAGES: dict[LeverRegion, str] = {"global": "jobs.lever.co", "eu": "jobs.eu.lever.co"}
_SITE_NAME: TypeAdapter[str] = TypeAdapter(
    LeverSiteName, config=ConfigDict(hide_input_in_errors=True)
)
_JOB_ID: TypeAdapter[str] = TypeAdapter(JobUuid)
_WORKPLACES: dict[str, Workplace] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "onsite": "onsite",
    "on-site": "onsite",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def require_lever_site_name(site: str) -> None:
    require_board_name(site, rule=_SITE_NAME, allowed="letters, digits, ., - or _")


def application_address(board: JobBoardAddress, job_id: str) -> str:
    return f"https://{_PAGES[region_of(board)]}/{board.name}/{job_id}/apply"


def region_of(board: JobBoardAddress) -> LeverRegion:
    return "eu" if board.region == "eu" else "global"


class LeverClient:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def list_jobs(self, site: str, *, region: LeverRegion = "global") -> BoardListing:
        require_lever_site_name(site)
        body = await fetch_feed(
            self._http,
            Asked(_POSTINGS_URL.format(host=_HOSTS[region], site=site), {"mode": "json"}),
            limits=listing_limits(self._settings),
        )
        return await read_listing(
            body,
            _listed_postings,
            partial(_parse_job, site),
            max_postings=self._settings.feed_max_postings,
        )

    async def read_application_form(self, board: JobBoardAddress, job_id: str) -> ApplicationForm:
        require_lever_site_name(board.name)
        try:
            _JOB_ID.validate_python(job_id)
        except ValidationError as error:
            raise JobIdInvalidError("a job id is a UUID in lower case") from error
        body = await fetch_feed(
            self._http,
            Asked(application_address(board, job_id)),
            limits=ResponseLimits(
                self._settings.application_form_timeout_seconds,
                self._settings.application_form_max_response_bytes,
            ),
            not_found=JobNotFoundError("the job does not exist or is closed"),
        )
        return await asyncio.to_thread(parse_application_form, body, site=board.name, job_id=job_id)


def _listed_postings(body: bytes) -> tuple[JsonValue, ...]:
    try:
        return LeverFeed.model_validate_json(body).root
    except ValidationError as error:
        raise FeedResponseInvalidError("the response is not a Lever job list") from error


def _parse_job(site: str, item: JsonValue) -> JobPosting:
    job = LeverPosting.model_validate(item)
    return JobPosting(
        platform="lever",
        board=site,
        external_id=job.id,
        company=None,
        title=job.title,
        locations=_locations(job.categories),
        workplace=_WORKPLACES.get(job.workplace_type or ""),
        description="\n\n".join(filter(None, _sections(job))),
        url=job.hosted_url,
        published_at=_moment(job.created_at),
        updated_at=None,
    )


def _locations(categories: LeverCategories | None) -> tuple[str, ...]:
    if categories is None:
        return ()
    return _distinct(categories.all_locations or ()) or _distinct((categories.location or "",))


def _distinct(names: tuple[str, ...]) -> tuple[str, ...]:
    stripped = (name.strip() for name in names)
    return tuple(dict.fromkeys(name for name in stripped if name))


def _sections(job: LeverPosting) -> Iterator[str]:
    yield html_to_text(job.description or "")
    yield from map(_list_section, job.lists or ())
    yield html_to_text(job.salary_description or "")
    yield html_to_text(job.additional or "")


def _list_section(section: LeverList) -> str:
    heading = (section.text or "").strip()
    items = html_to_text(f"<ul>{section.content or ''}</ul>")
    return "\n\n".join(filter(None, (heading, items)))


def _moment(milliseconds: int | None) -> datetime | None:
    return None if milliseconds is None else _EPOCH + timedelta(milliseconds=milliseconds)
