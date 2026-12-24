import asyncio
from collections.abc import Callable
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardUnavailableError,
    FeedResponseInvalidError,
)
from applywell.clients.lever import LeverClient
from applywell.config import Settings
from applywell.schemas.jobs import BoardListing
from applywell.schemas.lever import LeverRegion

type Handler = Callable[[httpx2.Request], httpx2.Response]


def job(job_id: str = "a1", **changes: JsonValue) -> dict[str, JsonValue]:
    posting: dict[str, JsonValue] = {
        "id": job_id,
        "text": " Staff Gardener ",
        "hostedUrl": f"https://jobs.example.com/orchard/{job_id}",
        "applyUrl": f"https://jobs.example.com/orchard/{job_id}/apply",
        "categories": {
            "location": "Lisbon",
            "allLocations": [" Lisbon ", "Porto", "Lisbon", " "],
            "team": "Grounds",
        },
        "workplaceType": "hybrid",
        "createdAt": 1_772_461_800_123,
        "country": "PT",
        "opening": "<div>We grow.</div>",
        "descriptionBody": "<div>The role.</div>",
        "description": "<div>We grow.</div><div><br></div><div>The role.</div>",
        "descriptionPlain": "We grow.\nThe role.\n",
        "lists": [
            {"text": "You will", "content": "\n<li>Prune</li>\n<li>Graft &amp; water</li>\n"},
            {"text": "You have ", "content": "<li><p>Boots</p></li><li><p>Patience</p></li>"},
        ],
        "salaryDescription": "<div>Paid monthly.</div>",
        "salaryDescriptionPlain": "Paid monthly.\n",
        "additional": "<div>Apply soon.</div>",
        "additionalPlain": "Apply soon.\n",
    }
    return {**posting, **changes}


def feed(*jobs: JsonValue) -> Handler:
    return lambda request: httpx2.Response(200, json=list(jobs))


async def list_jobs(
    settings: Settings,
    handler: Handler,
    site: str = "example-orchard",
    region: LeverRegion = "global",
) -> BoardListing:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await LeverClient(http, settings).list_jobs(site, region=region)


async def test_a_listing_becomes_job_postings(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job()))

    assert listing.rejected == ()
    [posting] = listing.postings
    assert posting.platform == "lever"
    assert posting.board == "example-orchard"
    assert posting.external_id == "a1"
    assert posting.company is None
    assert posting.title == "Staff Gardener"
    assert posting.locations == ("Lisbon", "Porto")
    assert posting.workplace == "hybrid"
    assert str(posting.url) == "https://jobs.example.com/orchard/a1"
    assert posting.published_at == datetime(2026, 3, 2, 14, 30, 0, 123_000, tzinfo=UTC)
    assert posting.updated_at is None


async def test_the_text_holds_every_part_once_in_page_order(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job()))

    assert listing.postings[0].description == (
        "We grow.\n\nThe role.\n\n"
        "You will\n\n- Prune\n- Graft & water\n\n"
        "You have\n\n- Boots\n- Patience\n\n"
        "Paid monthly.\n\n"
        "Apply soon."
    )


@pytest.mark.parametrize(
    ("lists", "middle"),
    [
        (None, []),
        ([], []),
        ([{}], []),
        ([{"text": " ", "content": ""}], []),
        ([{"text": "Perks", "content": None}], ["Perks"]),
        ([{"text": "", "content": "<li>Fruit</li>"}], ["- Fruit"]),
    ],
)
async def test_empty_lists_and_headings_leave_no_gaps(
    settings: Settings, lists: JsonValue, middle: list[str]
) -> None:
    listing = await list_jobs(settings, feed(job(lists=lists)))

    expected = ["We grow.\n\nThe role.", *middle, "Paid monthly.", "Apply soon."]
    assert listing.postings[0].description == "\n\n".join(expected)


async def test_unclosed_markup_in_one_part_does_not_hide_the_next(settings: Settings) -> None:
    listing = await list_jobs(
        settings,
        feed(
            job(
                description="<div>Intro<style>",
                lists=None,
                salaryDescription="<p>Pay<script>",
                additional="<p>End</p>",
            )
        ),
    )

    assert listing.postings[0].description == "Intro\n\nPay\n\nEnd"


async def test_absent_optional_fields_stay_empty(settings: Settings) -> None:
    bare: dict[str, JsonValue] = {
        "id": "b",
        "text": "Beekeeper",
        "hostedUrl": "https://jobs.example.com/b",
    }
    nulls = job(
        "c",
        categories=None,
        workplaceType=None,
        createdAt=None,
        description=None,
        lists=None,
        salaryDescription=None,
        additional=None,
    )

    listing = await list_jobs(settings, feed(bare, nulls))

    assert listing.rejected == ()
    for posting in listing.postings:
        assert (posting.locations, posting.workplace, posting.description) == ((), None, "")
        assert posting.published_at is None


@pytest.mark.parametrize(
    ("categories", "locations"),
    [
        ({"location": " Lisbon "}, ("Lisbon",)),
        ({"location": "Lisbon", "allLocations": None}, ("Lisbon",)),
        ({"location": "Lisbon", "allLocations": []}, ("Lisbon",)),
        ({"location": None, "allLocations": ["Porto", "Lisbon"]}, ("Porto", "Lisbon")),
        ({"location": " "}, ()),
        ({"location": "Lisbon", "allLocations": [" ", ""]}, ("Lisbon",)),
        ({}, ()),
    ],
)
async def test_locations_fall_back_to_the_single_location(
    settings: Settings, categories: JsonValue, locations: tuple[str, ...]
) -> None:
    listing = await list_jobs(settings, feed(job(categories=categories)))

    assert listing.postings[0].locations == locations


@pytest.mark.parametrize(
    ("value", "workplace"),
    [
        ("remote", "remote"),
        ("hybrid", "hybrid"),
        ("onsite", "onsite"),
        ("on-site", "onsite"),
        ("unspecified", None),
        ("moonbase", None),
        ("", None),
    ],
)
async def test_the_workplace_type_is_translated(
    settings: Settings, value: str, workplace: str | None
) -> None:
    listing = await list_jobs(settings, feed(job(workplaceType=value)))

    assert listing.postings[0].workplace == workplace


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"text": "   "}, "title"),
        ({"text": None}, "text"),
        ({"hostedUrl": "http://jobs.example.com/1"}, "hostedUrl"),
        ({"hostedUrl": None}, "hostedUrl"),
        ({"createdAt": -1}, "createdAt"),
        ({"createdAt": 253_402_300_800_000}, "createdAt"),
        ({"createdAt": 10**30}, "createdAt"),
        ({"createdAt": "1772461800123"}, "createdAt"),
        ({"categories": "Lisbon"}, "categories"),
        ({"categories": {"allLocations": [None]}}, "categories.allLocations.0"),
        ({"lists": [{"content": 5}]}, "lists.0.content"),
        ({"description": "<p>Nul\x00</p>"}, "description"),
        ({"salaryDescription": 5}, "salaryDescription"),
        ({"additional": "&#" + "1" * 5000 + ";"}, "content"),
    ],
)
async def test_a_malformed_posting_is_rejected_and_the_rest_are_returned(
    settings: Settings, changes: dict[str, JsonValue], field: str
) -> None:
    listing = await list_jobs(settings, feed(job("1"), job("2", **changes), job("3")))

    assert [posting.external_id for posting in listing.postings] == ["1", "3"]
    [rejected] = listing.rejected
    assert rejected.external_id == "2"
    assert rejected.reason.startswith(f"{field}: ")


async def test_the_latest_storable_creation_date_is_read(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job(createdAt=253_402_300_799_999)))

    assert listing.postings[0].published_at == datetime(
        9999, 12, 31, 23, 59, 59, 999_000, tzinfo=UTC
    )


async def test_a_repeated_id_keeps_the_first_and_reports_the_other(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job(text="First"), job(text="Second")))

    assert [posting.title for posting in listing.postings] == ["First"]
    assert [rejected.external_id for rejected in listing.rejected] == ["a1"]


@pytest.mark.parametrize(
    ("region", "host"), [("global", "api.lever.co"), ("eu", "api.eu.lever.co")]
)
async def test_the_region_chooses_the_host_and_one_request_reads_the_site(
    settings: Settings, region: LeverRegion, host: str
) -> None:
    requests: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(str(request.url))
        return feed(*(job(str(number)) for number in range(250)))(request)

    listing = await list_jobs(settings, handler, region=region)

    assert requests == [f"https://{host}/v0/postings/example-orchard?mode=json"]
    assert len(listing.postings) == 250


async def test_the_global_region_is_the_default(settings: Settings) -> None:
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return feed()(request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        listing = await LeverClient(http, settings).list_jobs("example")

    assert listing == BoardListing(postings=(), rejected=())
    assert hosts == ["api.lever.co"]


@pytest.mark.parametrize("site", ["example.com", ".example", "a..b", "a_b-c", "a" * 100])
async def test_a_site_name_with_dots_is_read_as_one_path_segment(
    settings: Settings, site: str
) -> None:
    paths: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.raw_path.decode())
        return feed(job())(request)

    listing = await list_jobs(settings, handler, site)

    assert paths == [f"/v0/postings/{site}?mode=json"]
    assert listing.postings[0].board == site


@pytest.mark.parametrize(
    "site",
    [
        "",
        ".",
        "..",
        "...",
        "a b",
        " a",
        "a/b",
        "../x",
        "a\\b",
        "a?mode=html",
        "a#b",
        "a%2Fb",
        "%2e%2e",
        "x@evil.example",
        "example\n",
        "é",
        "a" * 101,
    ],
)
async def test_an_unsafe_site_name_is_refused_before_any_request(
    settings: Settings, site: str
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        pytest.fail("a request was sent")

    with pytest.raises(BoardNameInvalidError):
        await list_jobs(settings, handler, site)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (404, BoardNotFoundError),
        (429, BoardUnavailableError),
        (503, BoardUnavailableError),
        (400, FeedResponseInvalidError),
    ],
)
async def test_an_error_status_gives_a_specific_error(
    settings: Settings, status: int, expected: type[Exception]
) -> None:
    body = {"ok": False, "error": "Document not found"}

    with pytest.raises(expected):
        await list_jobs(settings, lambda request: httpx2.Response(status, json=body))


async def test_a_slow_site_is_unavailable(settings: Settings) -> None:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        await asyncio.Event().wait()
        return httpx2.Response(200)

    quick = settings.model_copy(update={"feed_timeout_seconds": 0.1})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        with pytest.raises(BoardUnavailableError):
            await LeverClient(http, quick).list_jobs("example")


@pytest.mark.parametrize(
    "body", [b"<html></html>", b"", b"{}", b"null", b'{"ok": false}', b'"jobs"']
)
async def test_a_body_that_is_not_a_job_list_is_invalid(settings: Settings, body: bytes) -> None:
    with pytest.raises(FeedResponseInvalidError):
        await list_jobs(settings, lambda request: httpx2.Response(200, content=body))


async def test_the_size_and_posting_limits_apply(settings: Settings) -> None:
    small = settings.model_copy(update={"feed_max_response_bytes": 100})
    few = settings.model_copy(update={"feed_max_postings": 1})

    with pytest.raises(FeedResponseInvalidError, match="100 bytes"):
        await list_jobs(small, feed(job()))
    with pytest.raises(FeedResponseInvalidError, match="more than 1 postings"):
        await list_jobs(few, feed(job("1"), job("2")))
