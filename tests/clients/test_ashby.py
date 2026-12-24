from collections.abc import Callable
from datetime import UTC, datetime

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients.ashby import AshbyClient
from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardUnavailableError,
    FeedResponseInvalidError,
)
from applywell.config import Settings
from applywell.schemas.jobs import BoardListing, JobPosting

type Handler = Callable[[httpx2.Request], httpx2.Response]

FIRST_ID = "00000000-0000-4000-8000-000000000001"


def job(job_id: str = FIRST_ID, **changes: JsonValue) -> dict[str, JsonValue]:
    posting: dict[str, JsonValue] = {
        "id": job_id,
        "title": " Senior Lighthouse Keeper ",
        "location": "Lisbon",
        "secondaryLocations": [
            {"location": "Porto", "address": {}},
            {"location": " Lisbon "},
            {"location": "  "},
            {"location": None},
            {"location": "Faro"},
        ],
        "address": None,
        "isRemote": True,
        "workplaceType": "Hybrid",
        "isListed": True,
        "publishedAt": "2026-03-02T09:30:00.250+00:00",
        "jobUrl": f"https://jobs.example.com/example-orchard/{job_id}",
        "applyUrl": f"https://jobs.example.com/example-orchard/{job_id}/application",
        "descriptionHtml": "<p>Tend&nbsp;the lamp.</p><ul><li>Polish</li></ul>",
        "descriptionPlain": "Tend the lamp. Polish",
        "employmentType": "FullTime",
    }
    return {**posting, **changes}


def without(*names: str) -> dict[str, JsonValue]:
    return {name: value for name, value in job().items() if name not in names}


def feed(*jobs: JsonValue) -> Handler:
    return lambda request: httpx2.Response(200, json={"jobs": list(jobs), "apiVersion": "1"})


def no_request(request: httpx2.Request) -> httpx2.Response:
    pytest.fail("a request was sent")


async def list_jobs(
    settings: Settings, handler: Handler, board: str = "example-orchard"
) -> BoardListing:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await AshbyClient(http, settings).list_jobs(board)


async def only_posting(settings: Settings, item: JsonValue) -> JobPosting:
    listing = await list_jobs(settings, feed(item))
    assert listing.rejected == ()
    [posting] = listing.postings
    return posting


async def test_a_listing_becomes_job_postings(settings: Settings) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return feed(job())(request)

    listing = await list_jobs(settings, handler)

    assert str(requests[0].url) == ("https://api.ashbyhq.com/posting-api/job-board/example-orchard")
    assert listing.rejected == ()
    [posting] = listing.postings
    assert posting.platform == "ashby"
    assert posting.board == "example-orchard"
    assert posting.external_id == FIRST_ID
    assert posting.company is None
    assert posting.title == "Senior Lighthouse Keeper"
    assert posting.locations == ("Lisbon", "Porto", "Faro")
    assert posting.workplace == "hybrid"
    assert posting.description == "Tend the lamp.\n\n- Polish"
    assert str(posting.url) == f"https://jobs.example.com/example-orchard/{FIRST_ID}"
    assert posting.published_at == datetime(2026, 3, 2, 9, 30, 0, 250_000, tzinfo=UTC)
    assert posting.updated_at is None


@pytest.mark.parametrize(
    ("workplace_type", "is_remote", "workplace"),
    [
        ("Remote", True, "remote"),
        ("Hybrid", True, "hybrid"),
        ("OnSite", False, "onsite"),
        ("OnSite", True, "onsite"),
        (None, True, "remote"),
        (None, False, None),
        (None, None, None),
        ("Orbital", True, None),
    ],
)
async def test_the_workplace_type_wins_over_the_remote_flag(
    settings: Settings,
    workplace_type: str | None,
    is_remote: bool | None,
    workplace: str | None,
) -> None:
    posting = await only_posting(settings, job(workplaceType=workplace_type, isRemote=is_remote))

    assert posting.workplace == workplace


async def test_absent_optional_fields_stay_empty(settings: Settings) -> None:
    posting = await only_posting(
        settings,
        without(
            "location",
            "secondaryLocations",
            "isRemote",
            "workplaceType",
            "publishedAt",
            "descriptionHtml",
            "descriptionPlain",
        ),
    )

    assert (posting.locations, posting.workplace) == ((), None)
    assert (posting.description, posting.published_at) == ("", None)


async def test_null_optional_fields_stay_empty(settings: Settings) -> None:
    posting = await only_posting(
        settings,
        job(
            location=None,
            secondaryLocations=None,
            isRemote=None,
            workplaceType=None,
            publishedAt=None,
            descriptionHtml=None,
            descriptionPlain=None,
        ),
    )

    assert (posting.locations, posting.workplace) == ((), None)
    assert (posting.description, posting.published_at) == ("", None)


@pytest.mark.parametrize("html", [None, "", "<p> </p>", "<script>x()</script>"])
async def test_plain_text_is_used_when_the_html_has_no_text(
    settings: Settings, html: str | None
) -> None:
    posting = await only_posting(
        settings, job(descriptionHtml=html, descriptionPlain="\nTrim <the> wick.\n\nDaily.\n")
    )

    assert posting.description == "Trim <the> wick.\n\nDaily."


async def test_an_unlisted_job_is_neither_returned_nor_rejected(settings: Settings) -> None:
    hidden = job("hidden", isListed=False)
    broken_and_hidden = job("broken", isListed=False, title=None)

    listing = await list_jobs(settings, feed(hidden, broken_and_hidden, job("shown")))

    assert [posting.external_id for posting in listing.postings] == ["shown"]
    assert listing.rejected == ()


async def test_an_unlisted_job_does_not_claim_the_id_of_a_listed_one(
    settings: Settings,
) -> None:
    listing = await list_jobs(settings, feed(job(isListed=False, title="Hidden"), job()))

    assert [posting.title for posting in listing.postings] == ["Senior Lighthouse Keeper"]
    assert listing.rejected == ()


async def test_only_listed_jobs_count_towards_the_posting_limit(settings: Settings) -> None:
    two = settings.model_copy(update={"feed_max_postings": 2})

    listing = await list_jobs(two, feed(job("a"), job("hidden", isListed=False), job("b")))

    assert [posting.external_id for posting in listing.postings] == ["a", "b"]
    with pytest.raises(FeedResponseInvalidError, match="more than 2 postings"):
        await list_jobs(two, feed(job("a"), job("b"), job("c")))


async def test_a_job_that_does_not_say_whether_it_is_listed_is_rejected(
    settings: Settings,
) -> None:
    listing = await list_jobs(settings, feed(without("isListed")))

    assert listing.postings == ()
    [rejected] = listing.rejected
    assert rejected.external_id == FIRST_ID
    assert rejected.reason.startswith("isListed: ")


async def test_an_empty_board_gives_an_empty_listing(settings: Settings) -> None:
    listing = await list_jobs(settings, feed())

    assert listing == BoardListing(postings=(), rejected=())


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"title": "   "}, "title"),
        ({"title": None}, "title"),
        ({"jobUrl": "http://jobs.example.com/1"}, "jobUrl"),
        ({"jobUrl": None}, "jobUrl"),
        ({"publishedAt": "2026-03-02T09:30:00"}, "publishedAt"),
        ({"secondaryLocations": ["Porto"]}, "secondaryLocations.0"),
        ({"location": "Nul\x00l"}, "locations.0"),
    ],
)
async def test_a_malformed_job_is_rejected_and_the_rest_are_returned(
    settings: Settings, changes: dict[str, JsonValue], field: str
) -> None:
    listing = await list_jobs(settings, feed(job("a"), job("b", **changes), job("c")))

    assert [posting.external_id for posting in listing.postings] == ["a", "c"]
    [rejected] = listing.rejected
    assert rejected.external_id == "b"
    assert rejected.reason.startswith(f"{field}: ")


async def test_an_item_that_is_not_a_job_is_still_reported(settings: Settings) -> None:
    listing = await list_jobs(settings, feed("not a job", job()))

    assert len(listing.postings) == 1
    assert [rejected.external_id for rejected in listing.rejected] == [None]


async def test_a_repeated_id_keeps_the_first_and_reports_the_other(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job(title="First"), job(title="Second")))

    assert [posting.title for posting in listing.postings] == ["First"]
    assert [rejected.external_id for rejected in listing.rejected] == [FIRST_ID]


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx2.Response(404), BoardNotFoundError),
        (httpx2.Response(429), BoardUnavailableError),
        (httpx2.Response(500), BoardUnavailableError),
        (httpx2.Response(302), FeedResponseInvalidError),
        (httpx2.Response(200, content=b"<html></html>"), FeedResponseInvalidError),
        (httpx2.Response(200, json={"apiVersion": "1"}), FeedResponseInvalidError),
    ],
)
async def test_a_failed_read_gives_the_shared_errors(
    settings: Settings, response: httpx2.Response, expected: type[Exception]
) -> None:
    with pytest.raises(expected):
        await list_jobs(settings, lambda request: response)


async def test_a_timeout_makes_the_board_unavailable(settings: Settings) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(BoardUnavailableError):
        await list_jobs(settings, handler)


@pytest.mark.parametrize(
    ("board", "segment"),
    [
        ("Jerry.ai", "Jerry.ai"),
        ("Example Orchard", "Example%20Orchard"),
        ("..orchard", "..orchard"),
        ("a" * 100, "a" * 100),
    ],
)
async def test_a_real_world_board_name_is_sent_as_one_path_segment(
    settings: Settings, board: str, segment: str
) -> None:
    paths: list[tuple[str, bytes]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append((request.url.host, request.url.raw_path.removesuffix(b"?")))
        return feed(job())(request)

    listing = await list_jobs(settings, handler, board)

    assert paths == [("api.ashbyhq.com", f"/posting-api/job-board/{segment}".encode())]
    assert listing.postings[0].board == board


@pytest.mark.parametrize(
    "board",
    [
        "",
        " ",
        ".",
        "..",
        "...",
        ". .",
        "a/b",
        "../a",
        "a\\b",
        "a%2Fb",
        "%2e%2e",
        "a?x=1",
        "a#b",
        "a@example.com",
        "a:80",
        " lead",
        "trail ",
        "name\n",
        "tab\there",
        "é",
        "a" * 101,
    ],
)
async def test_an_unsafe_board_name_is_refused_before_any_request(
    settings: Settings, board: str
) -> None:
    with pytest.raises(BoardNameInvalidError):
        await list_jobs(settings, no_request, board)
