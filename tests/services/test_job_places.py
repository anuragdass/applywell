import asyncio
import itertools
import random
import threading

import pytest
from pydantic import ValidationError

from applywell.schemas.job_places import JobPlaces, PlaceNames
from applywell.schemas.jobs import BoardListing, JobPosting, RejectedPosting
from applywell.services import job_places
from applywell.services.job_places import place_listing, read_job_places
from tests.conftest import eventually

US = "us"
INDIA = "india"
BOTH = "us,india"
ELSEWHERE = "elsewhere"
UNCLEAR = "unclear"
US_AND_MORE = "us?"
INDIA_AND_MORE = "india?"

EXAMPLES = [
    ("San Francisco, CA", US),
    ("San Francisco, CA | New York, NY | London", US),
    ("US-SF-HQ, US-NYC, US-CHI, US-SEA", US),
    ("US-CA-Menlo Park", US),
    ("US-NJ Metro-Remote", US),
    ("Remote - US", US),
    ("US-Remote", US),
    ("Remote (US/Canada)", US),
    ("Remote in the US", US),
    ("United States of America", US),
    ("U.S.", US),
    ("u.s.", US),
    ("NYC", US),
    ("SF Bay Area", US),
    ("Washington, D.C.", US),
    ("Austin, TX", US),
    ("CA - San Francisco", US),
    ("Indiana - Indianapolis", US),
    ("Indianapolis, IN", US),
    ("SEA, SF, NYC, CHI", US),
    ("Atlanta, Georgia", US),
    ("Cambridge, MA", US),
    ("Delhi, NY", US),
    ("New Mexico", US),
    ("Remote - US (excluding CA, NY)", US),
    ("REMOTE IN US", US),
    ("Remote \u2014 US", US),
    ("SF, NY, Remote", US_AND_MORE),
    ("New York, US, Canada, Remote", US_AND_MORE),
    ("Remote, India", INDIA),
    ("Remote \u2013 India", INDIA),
    ("Bengaluru", INDIA),
    ("Beng\u200baluru", INDIA),
    ("Bengal\u016bru", INDIA),
    ("Bengaluru or Remote - India", INDIA),
    ("Gurgaon / Gurugram", INDIA),
    ("IN-Pune", INDIA),
    ("Thane,Maharashtra", INDIA),
    ("Hyderabad", INDIA),
    ("Delhi NCR", INDIA),
    ("Bangalore - DD", INDIA_AND_MORE),
    ("Punjab, India", INDIA),
    ("Bangalore (US shift)", INDIA),
    ("India - Remote; US - Remote", BOTH),
    ("London", ELSEWHERE),
    ("London, Ontario", ELSEWHERE),
    ("London, United Kingdom", ELSEWHERE),
    ("Toronto, CA", ELSEWHERE),
    ("CA-Toronto", ELSEWHERE),
    ("DE-Berlin-Trion Building", UNCLEAR),
    ("IL-Tel Aviv-MSO", ELSEWHERE),
    ("Germany - Remote", ELSEWHERE),
    ("Germany (Remote)", ELSEWHERE),
    ("Dublin, London, Paris, Berlin, Sweden (Remote)", ELSEWHERE),
    ("Poland OR Romania", ELSEWHERE),
    ("Hyderabad, Pakistan", ELSEWHERE),
    ("S\u00e3o Paulo", ELSEWHERE),
    ("South Africa", ELSEWHERE),
    ("Germany - Frankfurt", ELSEWHERE),
    ("Singapore - APAC", UNCLEAR),
    ("CA", UNCLEAR),
    ("IN", UNCLEAR),
    ("DE", UNCLEAR),
    ("Georgia", UNCLEAR),
    ("Cambridge", UNCLEAR),
    ("Birmingham", UNCLEAR),
    ("Punjab", UNCLEAR),
    ("Perth, WA", UNCLEAR),
    ("Toronto, OH", UNCLEAR),
    ("Remote", UNCLEAR),
    ("Global", UNCLEAR),
    ("Remote, Americas", UNCLEAR),
    ("Multiple locations", UNCLEAR),
    ("Home based - Worldwide", UNCLEAR),
    ("London, Remote", UNCLEAR),
    ("London or Remote", UNCLEAR),
    ("London, Springfield", UNCLEAR),
    ("Springfield, Canada", UNCLEAR),
    ("Remote - AI", UNCLEAR),
    ("Global (excluding US)", UNCLEAR),
    ("Status", UNCLEAR),
    ("Join us", UNCLEAR),
    ("JOIN US", UNCLEAR),
    ("Work with us in London", UNCLEAR),
    ("Indian Trail", UNCLEAR),
    ("N/A", UNCLEAR),
    ("\U0001f30d", UNCLEAR),
    ("", UNCLEAR),
    ("Ontario, California", US),
    ("Ontario, CA, USA", US_AND_MORE),
    ("Canada excl. Quebec\nUnited States", US_AND_MORE),
    ("New-York", US),
    ("PA Metro", US),
    ("VA Metro", US),
    ("South San Francisco, New York City, or Remote", US_AND_MORE),
    ("Fayetteville, NC", US_AND_MORE),
    ("Norfolk, VA", US_AND_MORE),
    ("Remote - US, excluding California", US_AND_MORE),
    ("India (US night shift)", INDIA),
    ("India (US/UK hours)", INDIA),
    ("India (US hours)", INDIA),
    ("India (US time)", INDIA),
    ("India (US timezone)", INDIA),
    ("India, US EST", INDIA_AND_MORE),
    ("London, in office", ELSEWHERE),
    ("London (in-office)", ELSEWHERE),
    ("Dublin (in office)", ELSEWHERE),
    ("Berlin (In Office)", ELSEWHERE),
    ("London, OR Berlin", ELSEWHERE),
    ("Paris, OR London", ELSEWHERE),
    ("Manila, NCR, Philippines", ELSEWHERE),
    ("NCR, Philippines", ELSEWHERE),
    ("Canada, UK (No US)", ELSEWHERE),
    ("Poland (US Eastern Time)", ELSEWHERE),
    ("Russia", ELSEWHERE),
    ("Palestine", ELSEWHERE),
    ("Victoria, Australia", ELSEWHERE),
    ("Remote uk", ELSEWHERE),
    ("NO-Oslo-MSO", ELSEWHERE),
    ("London, or Remote", UNCLEAR),
    ("Dublin, or Remote", UNCLEAR),
    ("London, Paris, or Remote", UNCLEAR),
    ("London (or Remote)", UNCLEAR),
    ("Canada, or Remote", UNCLEAR),
    ("Poland, or remote", UNCLEAR),
    ("Hybrid, or remote", UNCLEAR),
    ("Paris, in the metro area", UNCLEAR),
    ("London, OR Remote", UNCLEAR),
    ("LONDON, OR REMOTE", UNCLEAR),
    ("HYBRID OR REMOTE", UNCLEAR),
    ("Ontario, CA", UNCLEAR),
    ("ontario, ca", UNCLEAR),
    ("Ontario CA", UNCLEAR),
    ("CA - Ontario", UNCLEAR),
    ("Ontario, CA (Remote)", UNCLEAR),
    ("Ontario, CA - Warehouse", UNCLEAR),
    ("Canada - North America", UNCLEAR),
    ("Canada - Remote - North America", UNCLEAR),
    ("CA-Toronto-NAMER", UNCLEAR),
    ("UK - NAMER", UNCLEAR),
    ("Singapore - JAPAC", UNCLEAR),
    ("Singapore - APJC", UNCLEAR),
    ("UK-Remote-Everywhere", UNCLEAR),
    ("UK - World", UNCLEAR),
    ("Israel - Remote - Any country", UNCLEAR),
    ("Singapore - Bengalru", UNCLEAR),
    ("Canada - San Fransico", UNCLEAR),
    ("Remote (non-US)", UNCLEAR),
    ("Europe (non-US)", UNCLEAR),
    ("Outside the US", UNCLEAR),
    ("Remote (ex US)", UNCLEAR),
    ("Remote outside India", UNCLEAR),
    ("Canada excluding Quebec / US", UNCLEAR),
    ("Berlin - not remote / New York", UNCLEAR),
    ("Remote, excluding London, New York", UNCLEAR),
    ("Europe, excluding India/US", UNCLEAR),
    ("TOR", UNCLEAR),
    ("Portland, OR-", US),
    ("Toronto, ON\u2014", ELSEWHERE),
    ("London, IN-OFFICE", ELSEWHERE),
    ("LONDON, IN-OFFICE", ELSEWHERE),
    ("Manchester, New Hampshire", UNCLEAR),
    ("Panaji, GA", UNCLEAR),
    ("Panjim, GA", UNCLEAR),
    ("Goa", INDIA),
    ("Panaji, GA, India", INDIA_AND_MORE),
    ("On-site, London", ELSEWHERE),
    ("Toronto, ON", ELSEWHERE),
    ("Vancouver, CA", UNCLEAR),
    ("SEA", UNCLEAR),
    ("CHI", UNCLEAR),
    ("ATL", UNCLEAR),
    ("Panama City, PA", UNCLEAR),
    ("remote - pa", UNCLEAR),
]


def read(*locations: str) -> str:
    places = read_job_places(locations)
    if places.only_elsewhere:
        return ELSEWHERE
    named = ",".join(market for market in ("us", "india") if market in places.markets)
    if not named:
        return UNCLEAR
    return f"{named}?" if places.has_unplaced_text else named


STATE_CODES_READ_ALONE = [
    "AL",
    "AZ",
    "GA",
    "KY",
    "LA",
    "MA",
    "MD",
    "MN",
    "MO",
    "NC",
    "NE",
    "PA",
    "SC",
    "VA",
    "NY",
    "TX",
]
STATE_CODES_LEFT_UNCLEAR = ["AR", "CA", "CO", "DE", "ID", "IL", "IN", "ME", "MT", "TN", "PR"]


@pytest.mark.parametrize("code", STATE_CODES_READ_ALONE)
def test_a_state_code_alone_is_read_as_the_united_states(code: str) -> None:
    assert read(f"Remote - {code}") == US


@pytest.mark.parametrize("code", STATE_CODES_LEFT_UNCLEAR)
def test_a_code_that_may_mean_something_else_stays_unclear(code: str) -> None:
    assert read(f"Remote - {code}") == UNCLEAR


@pytest.mark.parametrize(("location", "expected"), EXAMPLES)
def test_a_place_text_is_read(location: str, expected: str) -> None:
    assert read(location) == expected


@pytest.mark.parametrize(
    ("locations", "expected"),
    [
        ((), UNCLEAR),
        (("London", "Toronto"), ELSEWHERE),
        (("London", "Remote"), UNCLEAR),
        (("London", "Austin"), US),
        (("Austin", "Pune"), BOTH),
        (("Austin", "Somewhere"), US_AND_MORE),
    ],
)
def test_several_place_texts_are_read_together(locations: tuple[str, ...], expected: str) -> None:
    assert read(*locations) == expected


@pytest.mark.parametrize(
    "location",
    [
        "a " * 500,
        "New " * 250,
        "CA, " * 250,
        "|" * 1000,
        "\ufdfa" * 1000,
        "u." * 500,
    ],
)
def test_the_largest_posting_is_read(location: str) -> None:
    locations = tuple(f"{number} {location}"[:1000] for number in range(500))

    assert read_job_places(locations).has_unplaced_text


FRAGMENTS = [
    *["London", "Austin", "Pune", "Perth", "Ontario", "New York", "India", "US", "us", "U.S."],
    *["IN", "OR", "ON", "in", "or", "on", "CA", "PA", "WA", "DE", "NO", "TOR", "SEA"],
    *["office", "site", "person", "remote", "the", "and", "no", "not", "excluding", "hours"],
    *["-", "\u2013", "\u2014", "(", ")", "[", "]", ",", ":", ";", "|", "/", "&", "+", ".", "_"],
    *[" ", "  ", "\n", "\u200b", "\u00a0", "\u0301", "7", "x", "\U0001f30d", ""],
]


def generated_texts() -> list[str]:
    pick = random.Random(20261225)  # noqa: S311
    pairs = ["".join(pair) for pair in itertools.product(FRAGMENTS, repeat=2)]
    longer = ["".join(pick.choices(FRAGMENTS, k=pick.randint(3, 12))) for _ in range(5000)]
    return pairs + longer


def test_no_text_makes_the_reader_raise() -> None:
    failed = []
    for text in generated_texts():
        try:
            read_job_places((text,))
        except Exception as error:
            failed.append((text, type(error).__name__))

    assert failed[:5] == []


def test_a_usual_country_has_to_be_one_the_name_is_shared_by() -> None:
    shared = {"Elsewhere": {"countries": ["GB"], "usual": "US", "is_city": True}}
    data = {"cities": {}, "regions": {}, "codes": {}, "abbreviations": {}, "shared": shared}

    with pytest.raises(ValidationError):
        PlaceNames.model_validate(data)


def posting(number: int, locations: tuple[str, ...]) -> JobPosting:
    return JobPosting(
        platform="greenhouse",
        board="example-orchard",
        external_id=str(number),
        company=None,
        title="Gardener",
        locations=locations,
        workplace=None,
        description="Grow things.",
        url="https://jobs.example.com/1",
        published_at=None,
        updated_at=None,
    )


async def test_a_large_listing_is_placed_in_order_reading_each_location_list_once(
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

    monkeypatch.setattr(job_places, "read_job_places", counted)

    placed = await place_listing(BoardListing(postings=postings, rejected=rejected))

    assert asked == lists
    assert tuple(it.posting for it in placed.postings) == postings
    assert placed.rejected == rejected
    expected = {locations: read_job_places(locations) for locations in lists}
    assert [it.places for it in placed.postings] == [expected[it.locations] for it in postings]


async def test_an_empty_listing_has_nothing_to_place() -> None:
    placed = await place_listing(BoardListing(postings=(), rejected=()))

    assert placed.postings == ()


@pytest.mark.parametrize("seconds", [None, 0.5], ids=["cancelled", "out of time"])
async def test_a_stopped_reading_reads_no_further_location_lists(
    monkeypatch: pytest.MonkeyPatch, seconds: float | None
) -> None:
    started = threading.Event()
    release = threading.Event()
    asked: list[tuple[str, ...]] = []

    def held(locations: tuple[str, ...]) -> JobPlaces:
        asked.append(locations)
        started.set()
        release.wait(5)
        return read_job_places(locations)

    monkeypatch.setattr(job_places, "read_job_places", held)
    listing = BoardListing(
        postings=tuple(posting(number, (f"Berlin {number}",)) for number in range(1000)),
        rejected=(),
    )

    async def limited() -> None:
        async with asyncio.timeout(seconds):
            await place_listing(listing)

    reading = asyncio.create_task(limited())
    await asyncio.to_thread(started.wait, 5)
    if seconds is None:
        reading.cancel()
    with pytest.raises(asyncio.CancelledError if seconds is None else TimeoutError):
        await reading
    release.set()

    async def first_call_finished() -> bool:
        return len(asked) >= job_places._READINGS_PER_THREAD_CALL

    await eventually(first_call_finished)
    assert len(asked) == job_places._READINGS_PER_THREAD_CALL
