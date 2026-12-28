import asyncio
import re
from functools import partial

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.greenhouse_form import parse_application_form
from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    FeedResponseInvalidError,
    JobIdInvalidError,
    JobNotFoundError,
    ResponseLimits,
    fetch_feed,
    listing_limits,
    read_listing,
    require_board_name,
)
from applywell.config import Settings
from applywell.schemas.application_forms import ApplicationForm
from applywell.schemas.greenhouse import (
    GreenhouseBoard,
    GreenhouseBoardName,
    GreenhouseJob,
    GreenhouseJobId,
)
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import BoardListing, JobPosting

_JOBS_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
_LOCATION_SEPARATORS = re.compile(r"[;|]")
_BOARD_NAME: TypeAdapter[str] = TypeAdapter(
    GreenhouseBoardName, config=ConfigDict(hide_input_in_errors=True)
)
_JOB_ID: TypeAdapter[str] = TypeAdapter(GreenhouseJobId)


def require_greenhouse_board_name(board: str) -> None:
    require_board_name(board, rule=_BOARD_NAME, allowed="letters, digits, - or _")


class GreenhouseClient:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def list_jobs(self, board: str) -> BoardListing:
        require_greenhouse_board_name(board)
        body = await fetch_feed(
            self._http,
            _JOBS_URL.format(board=board),
            params={"content": "true"},
            limits=listing_limits(self._settings),
        )
        return await read_listing(
            body,
            _listed_jobs,
            partial(_parse_job, board),
            max_postings=self._settings.feed_max_postings,
        )

    async def read_application_form(self, board: JobBoardAddress, job_id: str) -> ApplicationForm:
        require_greenhouse_board_name(board.name)
        try:
            _JOB_ID.validate_python(job_id)
        except ValidationError as error:
            raise JobIdInvalidError("a job id is a number of up to 18 digits") from error
        body = await fetch_feed(
            self._http,
            f"{_JOBS_URL.format(board=board.name)}/{job_id}",
            params={"questions": "true"},
            limits=ResponseLimits(
                self._settings.application_form_timeout_seconds,
                self._settings.application_form_max_response_bytes,
            ),
            not_found=JobNotFoundError("the job does not exist or is closed"),
        )
        return await asyncio.to_thread(
            parse_application_form, body, board=board.name, job_id=job_id
        )


def _listed_jobs(body: bytes) -> tuple[JsonValue, ...]:
    try:
        return GreenhouseBoard.model_validate_json(body).jobs
    except ValidationError as error:
        raise FeedResponseInvalidError("the response is not a Greenhouse job list") from error


def _parse_job(board: str, item: JsonValue) -> JobPosting:
    job = GreenhouseJob.model_validate(item)
    company = (job.company_name or "").strip()
    location = job.location.name if job.location else None
    return JobPosting(
        platform="greenhouse",
        board=board,
        external_id=str(job.id),
        company=company or None,
        title=job.title,
        locations=_split_locations(location or ""),
        workplace=None,
        description=html_to_text(job.content or "", entity_escaped=True),
        url=job.absolute_url,
        published_at=job.first_published,
        updated_at=job.updated_at,
    )


def _split_locations(names: str) -> tuple[str, ...]:
    parts = (part.strip() for part in _LOCATION_SEPARATORS.split(names))
    return tuple(dict.fromkeys(part for part in parts if part))
