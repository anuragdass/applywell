import asyncio
from functools import partial
from urllib.parse import quote

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.ashby_form import FORM_QUERY, parse_application_form
from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    Asked,
    FeedResponseInvalidError,
    JobIdInvalidError,
    ResponseLimits,
    fetch_feed,
    listing_limits,
    read_listing,
    require_board_name,
)
from applywell.config import Settings
from applywell.schemas.application_forms import ApplicationForm
from applywell.schemas.ashby import AshbyBoard, AshbyJob, AshbyVisibility
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import BoardListing, BoardName, JobPosting, JobUuid, Workplace

_JOBS_URL = "https://api.ashbyhq.com/posting-api/job-board/{board}"
_BOARD_NAME: TypeAdapter[str] = TypeAdapter(BoardName, config=ConfigDict(hide_input_in_errors=True))
_FORM_URL = "https://jobs.ashbyhq.com/api/non-user-graphql"
_JOB_ID: TypeAdapter[str] = TypeAdapter(JobUuid)
_WORKPLACES: dict[str, Workplace] = {"Remote": "remote", "Hybrid": "hybrid", "OnSite": "onsite"}


def application_address(board: str, job_id: str) -> str:
    return f"https://jobs.ashbyhq.com/{quote(board, safe='')}/{job_id}/application"


def require_ashby_board_name(board: str) -> None:
    require_board_name(board, rule=_BOARD_NAME, allowed="letters, digits, spaces, ., - or _")


class AshbyClient:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def list_jobs(self, board: str) -> BoardListing:
        require_ashby_board_name(board)
        body = await fetch_feed(
            self._http,
            Asked(_JOBS_URL.format(board=quote(board, safe=""))),
            limits=listing_limits(self._settings),
        )
        return await read_listing(
            body,
            _listed_jobs,
            partial(_parse_job, board),
            max_postings=self._settings.feed_max_postings,
        )

    async def read_application_form(self, board: JobBoardAddress, job_id: str) -> ApplicationForm:
        require_ashby_board_name(board.name)
        try:
            _JOB_ID.validate_python(job_id)
        except ValidationError as error:
            raise JobIdInvalidError("a job id is a UUID in lower case") from error
        body = await fetch_feed(
            self._http,
            Asked(
                _FORM_URL,
                {"op": "ApiJobPosting"},
                {
                    "operationName": "ApiJobPosting",
                    "variables": {
                        "organizationHostedJobsPageName": board.name,
                        "jobPostingId": job_id,
                    },
                    "query": FORM_QUERY,
                },
            ),
            limits=ResponseLimits(
                self._settings.application_form_timeout_seconds,
                self._settings.application_form_max_response_bytes,
            ),
        )
        return await asyncio.to_thread(
            parse_application_form, body, board=board.name, job_id=job_id
        )


def _listed_jobs(body: bytes) -> list[JsonValue]:
    try:
        feed = AshbyBoard.model_validate_json(body)
    except ValidationError as error:
        raise FeedResponseInvalidError("the response is not an Ashby job list") from error
    return [item for item in feed.jobs if not _is_unlisted(item)]


def _is_unlisted(item: JsonValue) -> bool:
    try:
        return not AshbyVisibility.model_validate(item).is_listed
    except ValidationError:
        return False


def _parse_job(board: str, item: JsonValue) -> JobPosting:
    job = AshbyJob.model_validate(item)
    return JobPosting(
        platform="ashby",
        board=board,
        external_id=job.id,
        company=None,
        title=job.title,
        locations=_locations(job),
        workplace=_workplace(job),
        description=_description(job),
        url=job.job_url,
        published_at=job.published_at,
        updated_at=None,
    )


def _locations(job: AshbyJob) -> tuple[str, ...]:
    names = (job.location, *(other.location for other in job.secondary_locations or ()))
    stripped = ((name or "").strip() for name in names)
    return tuple(dict.fromkeys(name for name in stripped if name))


def _workplace(job: AshbyJob) -> Workplace | None:
    if job.workplace_type is not None:
        return _WORKPLACES.get(job.workplace_type)
    return "remote" if job.is_remote else None


def _description(job: AshbyJob) -> str:
    text = html_to_text(job.description_html or "")
    return text or (job.description_plain or "").strip()
