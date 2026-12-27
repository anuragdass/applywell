from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial

import httpx2
from pydantic import ConfigDict, JsonValue, TypeAdapter, ValidationError

from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import (
    FeedResponseInvalidError,
    fetch_feed,
    listing_limits,
    read_listing,
    require_board_name,
)
from applywell.config import Settings
from applywell.schemas.jobs import BoardListing, JobPosting, Workplace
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
_SITE_NAME: TypeAdapter[str] = TypeAdapter(
    LeverSiteName, config=ConfigDict(hide_input_in_errors=True)
)
_WORKPLACES: dict[str, Workplace] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "onsite": "onsite",
    "on-site": "onsite",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def require_lever_site_name(site: str) -> None:
    require_board_name(site, rule=_SITE_NAME, allowed="letters, digits, ., - or _")


class LeverClient:
    def __init__(self, http: httpx2.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def list_jobs(self, site: str, *, region: LeverRegion = "global") -> BoardListing:
        require_lever_site_name(site)
        body = await fetch_feed(
            self._http,
            _POSTINGS_URL.format(host=_HOSTS[region], site=site),
            params={"mode": "json"},
            limits=listing_limits(self._settings),
        )
        return await read_listing(
            body,
            _listed_postings,
            partial(_parse_job, site),
            max_postings=self._settings.feed_max_postings,
        )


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
