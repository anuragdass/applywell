"""An invented career site that answers as Workday's do."""

import json
from dataclasses import dataclass, field

import httpx2
from pydantic import JsonValue

from applywell.schemas.job_boards import JobBoardAddress

ORCHARD = JobBoardAddress(platform="workday", name="orchard/Orchard_Careers", region="wd12")
HOST = "orchard.wd12.myworkdayjobs.com"
FEED = "/wday/cxs/orchard/Orchard_Careers"
PAGES = f"https://{HOST}/Orchard_Careers"
US = "bc33aa3152ec42d4995f4791a106ed09"
INDIA = "c4f78be1a8f14da0ab49ce1162348a5e"
CHALLENGE = httpx2.Response(429, headers={"cf-mitigated": "challenge"}, text="Are you a person?")


def path_of(job_id: str, title: str = "Gardener") -> str:
    return f"/job/Pune/{title.replace(' ', '-')}_{job_id}"


def details(**changes: JsonValue) -> dict[str, JsonValue]:
    return {
        "title": "Gardener",
        "jobDescription": "<p>We grow.</p><ul><li>Prune</li></ul>",
        "location": "Pune",
        "country": {"descriptor": "India", "id": INDIA},
        "startDate": "2026-03-02",
        "canApply": True,
        "posted": True,
        **changes,
    }


@dataclass
class WorkdaySite:
    jobs: dict[str, dict[str, JsonValue]] = field(default_factory=dict)
    """By their id, the newest first."""
    unlisted: set[str] = field(default_factory=set)
    """Open jobs that the list does not hold."""
    countries: dict[str, str] | None = None
    """Where a job is, by its id. None on a site without such a filter."""
    instead: dict[str, httpx2.Response] = field(default_factory=dict)
    """What is answered for a job, or for the list under "list"."""
    lists: list[dict[str, JsonValue]] = field(default_factory=list)
    opened: list[str] = field(default_factory=list)

    def add(self, *job_ids: str, **changes: JsonValue) -> None:
        self.jobs |= {job_id: details(**changes) for job_id in job_ids}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.url.host == HOST
        if request.method == "POST":
            assert request.url.path == f"{FEED}/jobs"
            return self._list(json.loads(request.content))
        return self._open(request.url.path.removeprefix(FEED))

    def _list(self, query: dict[str, JsonValue]) -> httpx2.Response:
        self.lists.append(query)
        if answer := self.instead.get("list"):
            return answer
        filters, offset, limit = query["appliedFacets"], query["offset"], query["limit"]
        assert isinstance(filters, dict)
        assert isinstance(offset, int)
        assert isinstance(limit, int)
        assert limit == 20
        wanted = filters.get("whereItIs")
        listed = [
            job_id
            for job_id in self.jobs
            if job_id not in self.unlisted
            and (wanted is None or (isinstance(wanted, list) and self._country(job_id) in wanted))
        ]
        return httpx2.Response(
            200,
            json={
                "total": 0 if offset else len(listed),
                "jobPostings": [
                    {"title": self._title(job_id), "externalPath": self._path(job_id)}
                    for job_id in listed[offset : offset + limit]
                ],
                "facets": self._facets(),
            },
        )

    def _open(self, path: str) -> httpx2.Response:
        job_id = path.rpartition("_")[2]
        self.opened.append(job_id)
        if answer := self.instead.get(job_id):
            return answer
        if job_id not in self.jobs:
            return httpx2.Response(404, json={"errorCode": "S21"})
        return httpx2.Response(200, json={"jobPostingInfo": self.jobs[job_id]})

    def _facets(self) -> list[JsonValue]:
        kinds: JsonValue = {
            "facetParameter": "timeType",
            "values": [{"descriptor": "Full time", "id": "f1", "count": 3}],
        }
        if self.countries is None:
            return [kinds]
        values: list[JsonValue] = [
            {"descriptor": country, "id": country, "count": 1}
            for country in sorted(set(self.countries.values()))
        ]
        return [
            kinds,
            {
                "facetParameter": "locationMainGroup",
                "values": [{"facetParameter": "whereItIs", "values": values}],
            },
        ]

    def _country(self, job_id: str) -> str | None:
        return self.countries.get(job_id) if self.countries else None

    def _title(self, job_id: str) -> str:
        return str(self.jobs[job_id]["title"])

    def _path(self, job_id: str) -> str:
        return path_of(job_id, self._title(job_id))
