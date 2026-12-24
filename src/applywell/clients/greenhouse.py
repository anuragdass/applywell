import re
from functools import partial

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    FeedResponseInvalidError,
    collect_listing,
    fetch_feed,
    require_board_name,
)
from applywell.config import Settings
from applywell.schemas.greenhouse import GreenhouseBoard, GreenhouseBoardName, GreenhouseJob
from applywell.schemas.jobs import BoardListing, JobPosting

_JOBS_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
_LOCATION_SEPARATORS = re.compile(r"[;|]")
_BOARD_NAME: TypeAdapter[str] = TypeAdapter(
    GreenhouseBoardName, config=ConfigDict(hide_input_in_errors=True)
)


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
            settings=self._settings,
        )
        try:
            feed = GreenhouseBoard.model_validate_json(body)
        except ValidationError as error:
            raise FeedResponseInvalidError("the response is not a Greenhouse job list") from error
        return collect_listing(
            feed.jobs, partial(_parse_job, board), max_postings=self._settings.feed_max_postings
        )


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
