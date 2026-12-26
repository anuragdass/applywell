import asyncio
import threading
import time
from collections.abc import Callable
from functools import partial

import httpx2
import pytest
from pydantic import JsonValue

from applywell.clients import ashby, greenhouse, job_feed, lever
from applywell.clients.job_feed import FeedResponseInvalidError, read_listing
from applywell.config import Settings
from applywell.schemas.jobs import BoardListing, JobPosting
from tests.conftest import eventually


def posting(item: JsonValue) -> JobPosting:
    assert isinstance(item, dict)
    return JobPosting.model_validate(
        {
            "platform": "greenhouse",
            "board": "example-orchard",
            "external_id": item["id"],
            "company": None,
            "title": "Gardener",
            "locations": (),
            "workplace": None,
            "description": "",
            "url": "https://jobs.example.com/1",
            "published_at": None,
            "updated_at": None,
        }
    )


async def read(
    *ids: JsonValue, parse: partial[JobPosting] | None = None, max_postings: int = 1000
) -> BoardListing:
    items: list[JsonValue] = [{"id": one} for one in ids]
    return await read_listing(
        b"", lambda body: items, parse or partial(posting), max_postings=max_postings
    )


@pytest.fixture
def one_item_a_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(job_feed, "_SECONDS_PER_TURN", 0.0)


@pytest.mark.usefixtures("one_item_a_turn")
async def test_order_rejections_and_repeated_ids_hold_across_turns() -> None:
    listing = await read("c", "a", 5, "c", "", "b")

    assert [it.external_id for it in listing.postings] == ["c", "a", "b"]
    assert [it.external_id for it in listing.rejected] == ["5", "c", None]
    assert listing.rejected[1].reason == "the id repeats an earlier posting"
    assert listing.rejected[0].reason.startswith("external_id: ")


async def test_an_empty_list_gives_an_empty_listing() -> None:
    assert await read() == BoardListing(postings=(), rejected=())


async def test_more_items_than_allowed_are_refused_before_any_is_parsed() -> None:
    parsed: list[JsonValue] = []

    def counted(item: JsonValue) -> JobPosting:
        parsed.append(item)
        return posting(item)

    with pytest.raises(FeedResponseInvalidError, match="more than 2 postings"):
        await read("a", "b", "c", parse=partial(counted), max_postings=2)

    assert parsed == []


async def test_an_unexpected_failure_in_the_thread_reaches_the_caller() -> None:
    def crash(item: JsonValue) -> JobPosting:
        raise RuntimeError("crash")

    with pytest.raises(RuntimeError, match="crash"):
        await read("a", parse=partial(crash))


@pytest.mark.parametrize("out_of_time", [False, True], ids=["cancelled", "out of time"])
async def test_a_stopped_reading_parses_no_further_than_its_turn(out_of_time: bool) -> None:
    parsed: list[JsonValue] = []

    def slow(item: JsonValue) -> JobPosting:
        time.sleep(0.01)
        parsed.append(item)
        return posting(item)

    time_limit = asyncio.timeout(None)

    async def limited() -> None:
        async with time_limit:
            await read(*(str(number) for number in range(1000)), parse=partial(slow))

    reading = asyncio.create_task(limited())

    async def started() -> bool:
        return bool(parsed)

    await eventually(started)
    if out_of_time:
        time_limit.reschedule(asyncio.get_running_loop().time())
    else:
        reading.cancel()
    with pytest.raises(TimeoutError if out_of_time else asyncio.CancelledError):
        await reading
    stopped_at = len(parsed)
    await read("next")

    # The turn under way ends by itself: a handful of items, and nothing after it.
    assert len(parsed) - stopped_at <= 6
    assert len(parsed) < 100


async def test_boards_read_at_once_take_turns_on_one_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_feed, "_SECONDS_PER_TURN", 0.0)
    parsed: list[tuple[str, int]] = []

    def noted(item: JsonValue) -> JobPosting:
        parsed.append((posting(item).external_id, threading.get_ident()))
        return posting(item)

    first, second = await asyncio.gather(
        read(*(f"a{number}" for number in range(20)), parse=partial(noted)),
        read("b0", "b1", parse=partial(noted)),
    )

    assert (len(first.postings), len(second.postings)) == (20, 2)
    assert len({thread for _, thread in parsed}) == 1
    assert [name for name, _ in parsed].index("b1") < 10


async def list_jobs(platform: str, settings: Settings, http: httpx2.AsyncClient) -> BoardListing:
    match platform:
        case "greenhouse":
            return await greenhouse.GreenhouseClient(http, settings).list_jobs("orchard")
        case "ashby":
            return await ashby.AshbyClient(http, settings).list_jobs("orchard")
        case _:
            return await lever.LeverClient(http, settings).list_jobs("orchard")


JOB: dict[str, JsonValue] = {
    "id": "a1",
    "title": "Gardener",
    "text": "Gardener",
    "absolute_url": "https://jobs.example.com/1",
    "jobUrl": "https://jobs.example.com/1",
    "hostedUrl": "https://jobs.example.com/1",
    "isListed": True,
}
FEEDS: dict[str, JsonValue] = {
    "greenhouse": {"jobs": [{**JOB, "id": 1}]},
    "ashby": {"jobs": [JOB]},
    "lever": [JOB],
}


@pytest.mark.parametrize("held", ["_listed", "html_to_text"], ids=["decoding", "parsing"])
@pytest.mark.parametrize("platform", ["greenhouse", "ashby", "lever"])
async def test_the_loop_runs_while_a_feed_is_read(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, platform: str, held: str
) -> None:
    client = {"greenhouse": greenhouse, "ashby": ashby, "lever": lever}[platform]
    name = held
    if held == "_listed":
        name = "_listed_postings" if platform == "lever" else "_listed_jobs"
    original: Callable[..., object] = getattr(client, name)
    loop = asyncio.get_running_loop()
    working = asyncio.Event()
    release = threading.Event()
    released: list[bool] = []

    def wait_for_the_loop(*arguments: object, **named: object) -> object:
        loop.call_soon_threadsafe(working.set)
        released.append(release.wait(5))
        return original(*arguments, **named)

    monkeypatch.setattr(client, name, wait_for_the_loop)
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=FEEDS[platform]))
    async with httpx2.AsyncClient(transport=transport) as http:
        reading = asyncio.create_task(list_jobs(platform, settings, http))
        async with asyncio.timeout(5):
            await working.wait()
        release.set()
        # Closing the client does not disturb a reading that already has its response.
        await http.aclose()
        listing = await reading

    assert released
    assert all(released)
    assert [it.title for it in listing.postings] == ["Gardener"]
