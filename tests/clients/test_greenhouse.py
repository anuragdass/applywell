import asyncio
import gzip
import html
import json
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime, timedelta, timezone
from email.utils import format_datetime

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients.greenhouse import GreenhouseClient
from applywell.clients.job_feed import (
    BoardNameInvalidError,
    BoardNotFoundError,
    BoardUnavailableError,
    FeedResponseInvalidError,
)
from applywell.config import Settings
from applywell.schemas.jobs import BoardListing

type Handler = Callable[[httpx2.Request], httpx2.Response]


def job(job_id: int = 101, **changes: JsonValue) -> dict[str, JsonValue]:
    posting: dict[str, JsonValue] = {
        "id": job_id,
        "title": " Staff Gardener ",
        "absolute_url": f"https://careers.example.com/jobs/{job_id}",
        "location": {"name": "Lisbon, PT; Porto, PT | Lisbon, PT ;"},
        "company_name": "Example Orchard",
        "content": html.escape("<p>Grow&nbsp;things.</p><ul><li>Prune</li></ul>"),
        "first_published": "2026-03-02T09:30:00-05:00",
        "updated_at": "2026-03-04T10:00:00Z",
        "offices": [],
        "departments": [],
        "metadata": None,
    }
    return {**posting, **changes}


def feed(*jobs: JsonValue) -> Handler:
    return lambda request: httpx2.Response(200, json={"jobs": list(jobs), "meta": {}})


async def list_jobs(
    settings: Settings, handler: Handler, board: str = "example-orchard"
) -> BoardListing:
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        return await GreenhouseClient(http, settings).list_jobs(board)


async def test_a_listing_becomes_job_postings(settings: Settings) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return feed(job())(request)

    listing = await list_jobs(settings, handler)

    assert str(requests[0].url) == (
        "https://boards-api.greenhouse.io/v1/boards/example-orchard/jobs?content=true"
    )
    assert listing.rejected == ()
    [posting] = listing.postings
    assert posting.platform == "greenhouse"
    assert posting.board == "example-orchard"
    assert posting.external_id == "101"
    assert posting.company == "Example Orchard"
    assert posting.title == "Staff Gardener"
    assert posting.locations == ("Lisbon, PT", "Porto, PT")
    assert posting.workplace is None
    assert posting.description == "Grow things.\n\n- Prune"
    assert str(posting.url) == "https://careers.example.com/jobs/101"
    assert posting.published_at == datetime(2026, 3, 2, 9, 30, tzinfo=timezone(timedelta(hours=-5)))
    assert posting.updated_at == datetime(2026, 3, 4, 10, tzinfo=UTC)


@pytest.mark.parametrize(
    ("content", "description"),
    [
        (None, ""),
        ("", ""),
        ("&lt;p&gt;Tea &amp;amp; cake&amp;nbsp;daily&lt;/p&gt;", "Tea & cake daily"),
        ("&lt;p&gt;Type &amp;amp;nbsp; literally&lt;/p&gt;", "Type &nbsp; literally"),
        ("&lt;p&gt;園芸 &amp;lt;script&amp;gt;&lt;/p&gt;", "園芸 <script>"),
    ],
)
async def test_escaped_content_is_read_as_text(
    settings: Settings, content: str | None, description: str
) -> None:
    listing = await list_jobs(settings, feed(job(content=content)))

    assert listing.postings[0].description == description


async def test_absent_optional_fields_stay_empty(settings: Settings) -> None:
    bare: dict[str, JsonValue] = {
        "id": 7,
        "title": "Beekeeper",
        "absolute_url": "https://boards.example.com/7",
    }

    listing = await list_jobs(
        settings, feed(bare, job(8, location={"name": None}, company_name=" "))
    )

    first, second = listing.postings
    assert (first.company, first.locations, first.description) == (None, (), "")
    assert (first.published_at, first.updated_at) == (None, None)
    assert (second.company, second.locations) == (None, ())


async def test_an_empty_board_gives_an_empty_listing(settings: Settings) -> None:
    listing = await list_jobs(settings, feed())

    assert listing == BoardListing(postings=(), rejected=())


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"title": "   "}, "title"),
        ({"title": None}, "title"),
        ({"title": "Nul\x00l"}, "title"),
        ({"absolute_url": "http://careers.example.com/1"}, "absolute_url"),
        ({"absolute_url": "javascript:alert(1)"}, "absolute_url"),
        ({"first_published": "2026-03-02T09:30:00"}, "first_published"),
        ({"location": "Lisbon"}, "location"),
    ],
)
async def test_a_malformed_posting_is_rejected_and_the_rest_are_returned(
    settings: Settings, changes: dict[str, JsonValue], field: str
) -> None:
    listing = await list_jobs(settings, feed(job(1), job(2, **changes), job(3)))

    assert [posting.external_id for posting in listing.postings] == ["1", "3"]
    [rejected] = listing.rejected
    assert rejected.external_id == "2"
    assert rejected.reason.startswith(f"{field}: ")


@pytest.mark.parametrize("item", ["not a job", {"title": "No id"}, {"id": True}])
async def test_a_posting_without_a_usable_id_is_still_reported(
    settings: Settings, item: JsonValue
) -> None:
    listing = await list_jobs(settings, feed(item, job()))

    assert len(listing.postings) == 1
    assert [rejected.external_id for rejected in listing.rejected] == [None]


async def test_a_repeated_id_keeps_the_first_and_reports_the_other(settings: Settings) -> None:
    listing = await list_jobs(settings, feed(job(5, title="First"), job(5, title="Second")))

    assert [posting.title for posting in listing.postings] == ["First"]
    assert [rejected.external_id for rejected in listing.rejected] == ["5"]


async def test_a_missing_board_is_not_found(settings: Settings) -> None:
    with pytest.raises(BoardNotFoundError):
        await list_jobs(settings, lambda request: httpx2.Response(404))


@pytest.mark.parametrize(
    ("status", "headers", "retry_after"),
    [
        (429, {"Retry-After": "120"}, 120),
        (429, {"Retry-After": "9" * 400}, 86_400),
        (503, {"Retry-After": "Fri, 31 Dec 9999 23:59:59 GMT"}, 86_400),
        (503, {"Retry-After": "Wed, 01 Jan 99999999999999999999 00:00:00 GMT"}, None),
        (429, {}, None),
        (429, {"Retry-After": "soon"}, None),
        (503, {"Retry-After": "Wed, 01 Jan 2020 00:00:00 GMT"}, 0),
        (503, {"Retry-After": "Wed, 01 Jan 2020 00:00:00 -0000"}, None),
        (500, {}, None),
    ],
)
async def test_a_busy_or_broken_board_is_unavailable(
    settings: Settings, status: int, headers: dict[str, str], retry_after: float | None
) -> None:
    with pytest.raises(BoardUnavailableError) as raised:
        await list_jobs(settings, lambda request: httpx2.Response(status, headers=headers))

    assert raised.value.retry_after_seconds == retry_after


async def test_a_retry_date_becomes_the_remaining_seconds(settings: Settings) -> None:
    later = format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True)

    with pytest.raises(BoardUnavailableError) as raised:
        await list_jobs(
            settings, lambda request: httpx2.Response(503, headers={"Retry-After": later})
        )

    assert raised.value.retry_after_seconds == pytest.approx(3600, abs=60)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx2.ConnectError, BoardUnavailableError),
        (httpx2.ReadTimeout, BoardUnavailableError),
        (httpx2.RemoteProtocolError, BoardUnavailableError),
        (httpx2.DecodingError, FeedResponseInvalidError),
    ],
)
async def test_a_failed_request_gives_a_specific_error(
    settings: Settings, failure: type[httpx2.RequestError], expected: type[Exception]
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise failure("boom", request=request)

    with pytest.raises(expected):
        await list_jobs(settings, handler)


@pytest.mark.parametrize("body", [b"<html></html>", b"", b"[]", b'{"meta": {}}', b'{"jobs": null}'])
async def test_a_body_that_is_not_a_job_list_is_invalid(settings: Settings, body: bytes) -> None:
    with pytest.raises(FeedResponseInvalidError):
        await list_jobs(settings, lambda request: httpx2.Response(200, content=body))


async def test_a_redirect_is_not_followed(settings: Settings) -> None:
    hosts: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(302, headers={"Location": "https://elsewhere.example.com/"})

    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(handler), follow_redirects=True
    ) as http:
        with pytest.raises(FeedResponseInvalidError):
            await GreenhouseClient(http, settings).list_jobs("example")

        assert not http.is_closed
    assert hosts == ["boards-api.greenhouse.io"]


async def test_a_trickling_response_is_cut_off_at_the_timeout(settings: Settings) -> None:
    async def trickle() -> AsyncGenerator[bytes]:
        while True:
            yield b" "
            await asyncio.sleep(0.01)

    quick = settings.model_copy(update={"feed_timeout_seconds": 0.2})

    async with asyncio.timeout(5):
        with pytest.raises(BoardUnavailableError):
            await list_jobs(quick, lambda request: httpx2.Response(200, content=trickle()))


@pytest.mark.parametrize("compressed", [False, True])
async def test_an_oversized_body_is_abandoned_while_streaming(
    settings: Settings, compressed: bool
) -> None:
    sent: list[int] = []

    async def endless() -> AsyncGenerator[bytes]:
        while True:
            chunk = b" " * 1000
            sent.append(len(chunk))
            yield gzip.compress(chunk) if compressed else chunk

    headers = {"Content-Encoding": "gzip"} if compressed else {}
    small = settings.model_copy(update={"feed_max_response_bytes": 4500})

    with pytest.raises(FeedResponseInvalidError, match="4500 bytes"):
        await list_jobs(
            small, lambda request: httpx2.Response(200, headers=headers, content=endless())
        )

    assert len(sent) <= 6


async def test_a_body_at_the_size_limit_is_read(settings: Settings) -> None:
    body = json.dumps({"jobs": [job()]}).encode()
    exact = settings.model_copy(update={"feed_max_response_bytes": len(body)})

    listing = await list_jobs(exact, lambda request: httpx2.Response(200, content=body))

    assert len(listing.postings) == 1


@pytest.mark.parametrize(
    "board", ["", "a/b", "..", "a?x=1", "a#b", "a b", "Jerry.ai", "name\n", "é", "a" * 101]
)
async def test_an_unsafe_board_name_is_refused_before_any_request(
    settings: Settings, board: str
) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        pytest.fail("a request was sent")

    with pytest.raises(BoardNameInvalidError, match=r"100 letters, digits, - or _$"):
        await list_jobs(settings, handler, board)


@pytest.mark.parametrize(
    "content",
    ["&#" + "1" * 5000 + ";", "&amp;#" + "1" * 5000 + ";", '<a x="&#' + "1" * 5000 + ';">'],
)
async def test_an_unreadable_reference_rejects_only_its_posting(
    settings: Settings, content: str
) -> None:
    listing = await list_jobs(settings, feed(job(1), job(2, content=content)))

    assert [posting.external_id for posting in listing.postings] == ["1"]
    [rejected] = listing.rejected
    assert rejected.external_id == "2"
    assert rejected.reason.startswith("content: ")


@pytest.mark.parametrize("job_id", [10**250, -(10**250), 2**63, -1, "x" * 201, "a\x00b"])
async def test_an_unstorable_id_rejects_only_its_posting(
    settings: Settings, job_id: int | str
) -> None:
    listing = await list_jobs(settings, feed(job(1), job(2) | {"id": job_id}))

    assert [posting.external_id for posting in listing.postings] == ["1"]
    assert [rejected.external_id for rejected in listing.rejected] == [None]


@pytest.mark.parametrize(
    "headers",
    [
        [("Content-Encoding", "gzip, gzip, gzip")],
        [("Content-Encoding", "gzip"), ("Content-Encoding", "gzip")],
        [("Content-Encoding", "gzip, identity")],
        [("Content-Encoding", "identity"), ("Content-Encoding", "gzip")],
    ],
)
async def test_a_body_encoded_more_than_once_is_not_decoded(
    settings: Settings, headers: list[tuple[str, str]]
) -> None:
    read: list[bool] = []

    async def body() -> AsyncGenerator[bytes]:
        read.append(True)
        yield gzip.compress(b"")

    with pytest.raises(FeedResponseInvalidError, match="more than once"):
        await list_jobs(
            settings, lambda request: httpx2.Response(200, headers=headers, content=body())
        )

    assert read == []


async def test_a_body_encoded_once_is_decoded(settings: Settings) -> None:
    body = gzip.compress(json.dumps({"jobs": [job()]}).encode())

    async def chunks() -> AsyncGenerator[bytes]:
        yield body

    listing = await list_jobs(
        settings,
        lambda request: httpx2.Response(
            200, headers={"Content-Encoding": "gzip"}, content=chunks()
        ),
    )

    assert len(listing.postings) == 1


class StalledStream(httpx2.AsyncByteStream):
    def __init__(self) -> None:
        self.stalled = asyncio.Event()
        self.closed = False

    async def __aiter__(self) -> AsyncGenerator[bytes]:
        yield b"{"
        self.stalled.set()
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


async def test_cancelling_mid_stream_stays_a_cancellation_and_closes_the_response(
    settings: Settings,
) -> None:
    stream = StalledStream()
    request = asyncio.create_task(
        list_jobs(settings, lambda request: httpx2.Response(200, stream=stream))
    )
    async with asyncio.timeout(5):
        await stream.stalled.wait()

    request.cancel()

    with pytest.raises(asyncio.CancelledError):
        await request
    assert stream.closed


async def test_the_transport_waits_as_long_as_the_feed_timeout(settings: Settings) -> None:
    seen: list[object] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"])
        return feed()(request)

    await list_jobs(settings.model_copy(update={"feed_timeout_seconds": 42}), handler)

    assert seen == [{"connect": 42, "read": 42, "write": 42, "pool": 42}]


async def test_a_feed_with_too_many_postings_is_refused(settings: Settings) -> None:
    two = settings.model_copy(update={"feed_max_postings": 2})

    assert len((await list_jobs(two, feed(job(1), job(2)))).postings) == 2
    with pytest.raises(FeedResponseInvalidError, match="more than 2 postings"):
        await list_jobs(two, feed({}, {}, {}))
