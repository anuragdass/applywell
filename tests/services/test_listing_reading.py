import asyncio
import threading
from collections.abc import Callable

import pytest

from applywell.schemas.experience import ExperienceAsked, PostingExperience
from applywell.schemas.job_places import JobPlaces
from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import BoardListing, JobPosting, RejectedPosting
from applywell.services import listing_reading
from applywell.services.experience_asked import read_experience_asked
from applywell.services.job_places import read_job_places
from applywell.services.job_traits import read_job_traits
from applywell.services.listing_reading import read_listing_details
from tests.conftest import eventually

FIVE_YEARS = "You have 5+ years of experience in pruning."
NO_YEARS = PostingExperience(state="none_stated", minimum_years=None, evidence=None)


def posting(
    number: int,
    locations: tuple[str, ...] = (),
    *,
    title: str = "Gardener",
    description: str = "Grow things.",
) -> JobPosting:
    return JobPosting(
        platform="greenhouse",
        board="example-orchard",
        external_id=str(number),
        company=None,
        title=title,
        locations=locations,
        workplace=None,
        description=description,
        url="https://jobs.example.com/1",
        published_at=None,
        updated_at=None,
    )


async def test_a_large_listing_is_read_in_order_reading_each_location_list_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lists = [
        (),
        ("Austin, TX",),
        ("Pune", "Austin, TX"),
        ("Austin, TX", "Pune"),
        ("Austin, TX",) * 500,
        tuple(f"Office {number}" for number in range(500)),
        *((f"Berlin {number}",) for number in range(250)),
    ]
    postings = tuple(posting(number, lists[number % len(lists)]) for number in range(10_000))
    rejected = (RejectedPosting(external_id=None, reason="no title"),)
    asked: list[tuple[str, ...]] = []

    def counted(locations: tuple[str, ...]) -> JobPlaces:
        asked.append(locations)
        return read_job_places(locations)

    monkeypatch.setattr(listing_reading, "read_job_places", counted)

    read = await read_listing_details(BoardListing(postings=postings, rejected=rejected))

    assert asked == lists
    assert tuple(it.posting for it in read.postings) == postings
    assert read.rejected == rejected
    expected = {locations: read_job_places(locations) for locations in lists}
    assert [it.places for it in read.postings] == [expected[it.locations] for it in postings]


async def test_each_posting_gets_the_years_its_own_title_and_description_ask_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    postings = (
        posting(1, description=FIVE_YEARS),
        posting(2),
        posting(3, description=FIVE_YEARS),
        posting(4, title="Gardener, 2+ years of experience"),
        posting(5, description="Experience: 3 decades of 7 years."),
    )
    asked: list[tuple[str, str]] = []

    def counted(title: str, description: str) -> ExperienceAsked:
        asked.append((title, description))
        return read_experience_asked(title, description)

    monkeypatch.setattr(listing_reading, "read_experience_asked", counted)

    read = await read_listing_details(BoardListing(postings=postings, rejected=()))

    assert len(asked) == len(set(asked)) == 4
    five = PostingExperience(state="decided", minimum_years=5, evidence=FIVE_YEARS)
    assert [it.experience for it in read.postings[:3]] == [five, NO_YEARS, five]
    assert read.postings[3].experience.minimum_years == 2
    assert [it.experience for it in read.postings] == [
        PostingExperience.from_asked(read_experience_asked(it.title, it.description))
        for it in postings
    ]


async def test_each_posting_gets_the_traits_its_own_title_and_places_state() -> None:
    postings = (
        posting(1, ("Pune",), title="Senior Gardener"),
        posting(2, ("Remote - US",), title="Senior Gardener"),
        posting(3, ("Pune",), title="Gardener"),
    )

    read = await read_listing_details(BoardListing(postings=postings, rejected=()))

    assert [it.traits for it in read.postings] == [
        JobTraits(levels=("senior",), cities=("Pune",)),
        JobTraits(levels=("senior",), workplaces=("remote",)),
        JobTraits(cities=("Pune",)),
    ]


async def test_an_empty_listing_has_nothing_to_read() -> None:
    read = await read_listing_details(BoardListing(postings=(), rejected=()))

    assert read.postings == ()


@pytest.mark.parametrize("seconds", [None, 0.5], ids=["cancelled", "out of time"])
@pytest.mark.parametrize(
    ("reader", "real", "per_thread_call"),
    [
        (
            "read_job_places",
            read_job_places,
            listing_reading._TITLES_AND_PLACES_PER_THREAD_CALL,
        ),
        (
            "read_job_traits",
            read_job_traits,
            listing_reading._TITLES_AND_PLACES_PER_THREAD_CALL,
        ),
        (
            "read_experience_asked",
            read_experience_asked,
            listing_reading._DESCRIPTIONS_PER_THREAD_CALL,
        ),
    ],
    ids=["places", "traits", "experience"],
)
async def test_a_stopped_reading_reads_no_further_than_the_piece_in_hand(
    monkeypatch: pytest.MonkeyPatch,
    seconds: float | None,
    reader: str,
    real: Callable[..., object],
    per_thread_call: int,
) -> None:
    started = threading.Event()
    release = threading.Event()
    asked: list[tuple[object, ...]] = []

    def held(*arguments: object) -> object:
        asked.append(arguments)
        if len(asked) == 1:
            started.set()
            release.wait(5)
        return real(*arguments)

    monkeypatch.setattr(listing_reading, reader, held)
    listing = BoardListing(
        postings=tuple(
            posting(number, (f"Berlin {number}",), description=f"Plot {number}.")
            for number in range(per_thread_call + 1)
        ),
        rejected=(),
    )

    async def limited() -> None:
        async with asyncio.timeout(seconds):
            await read_listing_details(listing)

    reading = asyncio.create_task(limited())
    await asyncio.to_thread(started.wait, 5)
    if seconds is None:
        reading.cancel()
    with pytest.raises(asyncio.CancelledError if seconds is None else TimeoutError):
        await reading
    release.set()

    async def first_call_finished() -> bool:
        return len(asked) >= per_thread_call

    await eventually(first_call_finished)
    assert len(asked) == per_thread_call
