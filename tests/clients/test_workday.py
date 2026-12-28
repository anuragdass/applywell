from collections.abc import Mapping
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardRefusedError,
    BoardUnavailableError,
    FeedResponseInvalidError,
    JobFeedError,
)
from applywell.clients.workday import WorkdayClient
from applywell.config import Settings
from applywell.schemas.job_boards import JobBoardAddress
from applywell.schemas.jobs import BoardListing, JobPosting, Workplace
from tests.clients.workday_site import (
    CHALLENGE,
    INDIA,
    ORCHARD,
    PAGES,
    US,
    WorkdaySite,
    details,
)


@pytest.fixture
def site() -> WorkdaySite:
    return WorkdaySite()


@pytest.fixture
def quick(settings: Settings) -> Settings:
    return settings.model_copy(update={"workday_pause_seconds": 0})


async def read(
    site: WorkdaySite,
    settings: Settings,
    known: Mapping[str, JobPosting] | None = None,
    board: JobBoardAddress = ORCHARD,
) -> BoardListing:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(site)) as http:
        return await WorkdayClient(http, settings).list_jobs(board, known or {})


def by_id(listing: BoardListing) -> dict[str, JobPosting]:
    return {one.external_id: one for one in listing.postings}


async def test_a_job_is_read_from_its_own_page(site: WorkdaySite, quick: Settings) -> None:
    site.add("R-7", title="Head Gardener", additionalLocations=["Nashik", " Pune, India "])

    listing = await read(site, quick)

    assert (listing.rejected, listing.unfinished) == ((), False)
    [posting] = listing.postings
    assert posting == JobPosting.model_validate(
        {
            "platform": "workday",
            "board": "orchard/Orchard_Careers",
            "external_id": "R-7",
            "company": None,
            "title": "Head Gardener",
            "locations": ("Pune, India", "Nashik"),
            "workplace": None,
            "description": "We grow.\n\n- Prune",
            "url": f"{PAGES}/job/Pune/Head-Gardener_R-7",
            "published_at": datetime(2026, 3, 2, tzinfo=UTC),
            "updated_at": None,
        }
    )


@pytest.mark.parametrize(
    ("location", "country", "places"),
    [
        ("Pune", "India", ("Pune, India",)),
        ("India - Pune", "India", ("India - Pune",)),
        ("", "India", ("India",)),
        (None, "India", ("India",)),
        ("Pune", None, ("Pune",)),
        (None, None, ()),
    ],
)
async def test_the_first_place_says_its_country(
    site: WorkdaySite,
    quick: Settings,
    location: str | None,
    country: str | None,
    places: tuple[str, ...],
) -> None:
    site.add("R1", location=location, country=country and {"descriptor": country})

    [posting] = (await read(site, quick)).postings

    assert posting.locations == places


@pytest.mark.parametrize(
    ("says", "workplace"),
    [
        ("Remote", "remote"),
        (" Hybrid ", "hybrid"),
        ("On-site", "onsite"),
        ("Office - Flexible", None),
        (None, None),
    ],
)
async def test_the_workplace_is_taken_only_where_it_is_clear(
    site: WorkdaySite, quick: Settings, says: str | None, workplace: Workplace | None
) -> None:
    site.add("R1", remoteType=says)

    [posting] = (await read(site, quick)).postings

    assert posting.workplace == workplace


async def test_every_page_of_the_list_is_read_by_the_total_of_the_first(
    site: WorkdaySite, quick: Settings
) -> None:
    site.add(*(f"R{number}" for number in range(45)))

    listing = await read(site, quick)

    assert set(by_id(listing)) == set(site.jobs)
    assert [one["offset"] for one in site.lists] == [0, 20, 40]


async def test_only_the_newest_jobs_of_a_large_company_are_read(
    site: WorkdaySite, quick: Settings
) -> None:
    site.add(*(f"R{number}" for number in range(100)))

    listing = await read(site, quick.model_copy(update={"workday_jobs_per_company": 40}))

    assert set(by_id(listing)) == {f"R{number}" for number in range(40)}


async def test_only_the_countries_that_jobs_are_looked_for_in_are_asked_for(
    site: WorkdaySite, quick: Settings
) -> None:
    site.add("R1", "R2", "R3")
    site.countries = {"R1": US, "R2": "somewhere-else", "R3": INDIA}

    listing = await read(site, quick)

    assert set(by_id(listing)) == {"R1", "R3"}
    assert site.lists[-1]["appliedFacets"] == {"whereItIs": [US, INDIA]}


async def test_a_known_job_is_not_opened_again_until_its_address_changes(
    site: WorkdaySite, quick: Settings
) -> None:
    site.add("R1", "R2")
    known = by_id(await read(site, quick))
    site.opened.clear()
    site.jobs["R2"] = details(title="Head Gardener")
    site.add("R3")

    listing = await read(site, quick, known)

    assert sorted(site.opened) == ["R2", "R3"]
    assert {key: one.title for key, one in by_id(listing).items()} == {
        "R1": "Gardener",
        "R2": "Head Gardener",
        "R3": "Gardener",
    }


@pytest.mark.parametrize("closed", ["gone", "not posted", "takes nobody"])
async def test_a_job_leaves_only_when_its_own_page_says_so(
    site: WorkdaySite, quick: Settings, closed: str
) -> None:
    site.add("R1", "R2", "R3")
    known = by_id(await read(site, quick))
    site.unlisted = {"R1", "R2"}
    if closed == "gone":
        del site.jobs["R1"]
    else:
        site.jobs["R1"]["posted" if closed == "not posted" else "canApply"] = False

    listing = await read(site, quick, known)

    assert set(by_id(listing)) == {"R2", "R3"}


async def test_what_is_not_read_in_time_waits_and_nothing_known_is_lost(
    site: WorkdaySite, quick: Settings
) -> None:
    site.add("R1", "R2")
    known = by_id(await read(site, quick))
    site.unlisted = {"R1"}
    site.add("R3")

    out_of_time = quick.model_copy(update={"workday_details_seconds": 0})
    listing = await read(site, out_of_time, known)
    nothing_new = await read(site, out_of_time, {**known, "R3": known["R1"]})
    del site.jobs["R3"]
    only_checks = await read(site, out_of_time, known)

    assert (set(by_id(listing)), listing.unfinished) == ({"R1", "R2"}, True)
    assert nothing_new.unfinished
    assert (set(by_id(only_checks)), only_checks.unfinished) == ({"R1", "R2"}, False)


@pytest.mark.parametrize(
    ("answer", "unfinished"),
    [(CHALLENGE, False), (httpx2.Response(503), True)],
)
async def test_a_site_that_stops_answering_keeps_what_was_read(
    site: WorkdaySite, quick: Settings, answer: httpx2.Response, unfinished: bool
) -> None:
    site.add("R1", "R2", "R3")
    site.instead["R2"] = answer

    listing = await read(site, quick)

    assert (set(by_id(listing)), listing.unfinished) == ({"R1"}, unfinished)
    assert site.opened == ["R1", "R2"]


@pytest.mark.parametrize(
    "page",
    [
        {"jobPostingInfo": {"title": "Gardener"}},
        {"jobPostingInfo": details(title="  ")},
        {"jobPostingInfo": details(jobDescription="&#99999999999999999999;" * 3)},
        "nothing",
    ],
)
async def test_a_page_that_cannot_be_read_is_reported_and_the_others_are_kept(
    site: WorkdaySite, quick: Settings, page: JsonValue
) -> None:
    site.add("R1", "R2")
    site.instead["R1"] = httpx2.Response(200, json=page)

    listing = await read(site, quick)

    assert "R2" in by_id(listing)
    assert [one.external_id for one in listing.rejected] in (["R1"], [])
    assert len(listing.postings) + len(listing.rejected) == 2


async def test_a_page_with_a_strange_status_is_reported(site: WorkdaySite, quick: Settings) -> None:
    site.add("R1", "R2")
    site.instead["R1"] = httpx2.Response(302, headers={"location": "https://elsewhere.example"})

    listing = await read(site, quick)

    assert set(by_id(listing)) == {"R2"}
    assert [one.external_id for one in listing.rejected] == ["R1"]


@pytest.mark.parametrize(
    "path",
    [
        None,
        "https://elsewhere.example/job/Pune/Gardener_R1",
        "//elsewhere.example/job/Gardener_R1",
        "/job/../../../admin_R1",
        "/job/Pune/Gardener_R1?redirect=1",
        "/login",
    ],
)
async def test_an_address_that_leads_elsewhere_is_never_opened(
    site: WorkdaySite, quick: Settings, path: str | None
) -> None:
    site.instead["list"] = httpx2.Response(
        200, json={"total": 1, "jobPostings": [{"title": "Gardener", "externalPath": path}]}
    )

    listing = await read(site, quick)

    assert (listing.postings, site.opened) == ((), [])
    assert [one.external_id for one in listing.rejected] == [None]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (CHALLENGE, BoardRefusedError),
        (httpx2.Response(429, headers={"Retry-After": "60"}), BoardUnavailableError),
        (httpx2.Response(503), BoardUnavailableError),
        (httpx2.Response(404), BoardNotFoundError),
        (httpx2.Response(422), BoardNotFoundError),
        (httpx2.Response(200, json={"total": -1, "jobPostings": []}), FeedResponseInvalidError),
        (httpx2.Response(200, text="<html>"), FeedResponseInvalidError),
    ],
)
async def test_a_list_that_cannot_be_read_is_an_error(
    site: WorkdaySite, quick: Settings, answer: httpx2.Response, error: type[JobFeedError]
) -> None:
    site.instead["list"] = answer

    with pytest.raises(error):
        await read(site, quick)


@pytest.mark.parametrize("name", ["orchard", "Orchard/Careers", "orchard/Our Careers", "a/b/c"])
async def test_a_name_that_no_site_can_have_is_not_asked_for(
    site: WorkdaySite, quick: Settings, name: str
) -> None:
    board = ORCHARD.model_copy(update={"name": name})

    with pytest.raises(BoardNameInvalidError):
        await read(site, quick, board=board)

    assert site.lists == []


async def test_there_is_a_pause_before_every_request_but_the_first(
    site: WorkdaySite, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pauses: list[float] = []

    async def note(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr("applywell.clients.workday.asyncio.sleep", note)
    site.add("R1", "R2")

    await read(site, settings.model_copy(update={"workday_pause_seconds": 2}))

    assert pauses == [2, 2]
