from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import unquote

from pydantic import ConfigDict, HttpUrl, TypeAdapter, ValidationError

from applywell.clients.ashby import require_ashby_board_name
from applywell.clients.greenhouse import require_greenhouse_board_name
from applywell.clients.lever import require_lever_site_name
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import Platform
from applywell.schemas.lever import LeverRegion


class JobBoardLinkError(Exception):
    pass


class NotALinkError(JobBoardLinkError):
    pass


class UnsupportedSiteError(JobBoardLinkError):
    pass


class NoCompanyInLinkError(JobBoardLinkError):
    pass


@dataclass(frozen=True)
class _Site:
    platform: Platform
    region: LeverRegion | None = None


_SITES = {
    "boards.greenhouse.io": _Site("greenhouse"),
    "job-boards.greenhouse.io": _Site("greenhouse"),
    "boards.eu.greenhouse.io": _Site("greenhouse"),
    "job-boards.eu.greenhouse.io": _Site("greenhouse"),
    "jobs.ashbyhq.com": _Site("ashby"),
    "jobs.lever.co": _Site("lever", "global"),
    "jobs.eu.lever.co": _Site("lever", "eu"),
}
_NAME_RULES: dict[Platform, Callable[[str], None]] = {
    "greenhouse": require_greenhouse_board_name,
    "ashby": require_ashby_board_name,
    "lever": require_lever_site_name,
}
_DEFAULT_PORTS = {"http": 80, "https": 443}
_URL: TypeAdapter[HttpUrl] = TypeAdapter(HttpUrl, config=ConfigDict(hide_input_in_errors=True))


def job_board_address(link: str) -> JobBoardAddress:
    url = _parse(link)
    site = _site(url)
    name = _company_name(url, site.platform)
    _NAME_RULES[site.platform](name)
    return JobBoardAddress(platform=site.platform, name=name, region=site.region)


def _parse(link: str) -> HttpUrl:
    text = link.strip()
    if not text.isprintable():
        raise NotALinkError("the text holds characters that a link cannot have")
    if not text.lower().startswith(("https://", "http://")):
        text = f"https://{text}"
    try:
        url = _URL.validate_python(text)
    except ValidationError as error:
        raise NotALinkError("the text is not a link") from error
    if "." not in (url.host or ""):
        raise NotALinkError("the text is not a link")
    return url


def _site(url: HttpUrl) -> _Site:
    site = _SITES.get((url.host or "").removeprefix("www."))
    plain = not (url.username or url.password) and url.port == _DEFAULT_PORTS[url.scheme]
    if site is None or not plain:
        raise UnsupportedSiteError("the link is not to a supported job board")
    return site


def _company_name(url: HttpUrl, platform: Platform) -> str:
    segments = [unquote(segment) for segment in (url.path or "").split("/") if segment]
    if platform == "greenhouse" and segments[:1] == ["embed"]:
        name = dict(url.query_params()).get("for")
    else:
        name = next(iter(segments), None)
    if not name:
        raise NoCompanyInLinkError("the link does not name a company")
    return name
