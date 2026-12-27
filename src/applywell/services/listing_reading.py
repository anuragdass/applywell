import asyncio
from collections.abc import Callable, Iterable
from itertools import batched

from applywell.schemas.experience import PostingExperience
from applywell.schemas.job_boards import ReadListing, ReadPosting
from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import BoardListing, JobPosting, Workplace
from applywell.services.experience_asked import read_experience_asked
from applywell.services.job_places import read_job_places
from applywell.services.job_traits import read_job_traits

# A thread cannot be stopped, so a cancelled reading ends only between two of these.
_TITLES_AND_PLACES_PER_THREAD_CALL = 100
# Fewer than of places: one hostile description takes about half a second to read.
_DESCRIPTIONS_PER_THREAD_CALL = 10


async def read_listing_details(listing: BoardListing) -> ReadListing:
    places = await read_once_each(
        (posting.locations for posting in listing.postings),
        read_job_places,
        _TITLES_AND_PLACES_PER_THREAD_CALL,
    )
    traits = await read_once_each(
        map(_traits_key, listing.postings), _read_traits, _TITLES_AND_PLACES_PER_THREAD_CALL
    )
    asked = await read_once_each(
        ((posting.title, posting.description) for posting in listing.postings),
        _read_experience,
        _DESCRIPTIONS_PER_THREAD_CALL,
    )
    return ReadListing(
        postings=tuple(
            ReadPosting(
                posting=posting,
                places=places[posting.locations],
                experience=asked[posting.title, posting.description],
                traits=traits[_traits_key(posting)],
            )
            for posting in listing.postings
        ),
        rejected=listing.rejected,
    )


type _TraitsKey = tuple[str, tuple[str, ...], Workplace | None]


def _traits_key(posting: JobPosting) -> _TraitsKey:
    return posting.title, posting.locations, posting.workplace


def _read_traits(key: _TraitsKey) -> JobTraits:
    return read_job_traits(*key)


def _read_experience(title_and_description: tuple[str, str]) -> PostingExperience:
    return PostingExperience.from_asked(read_experience_asked(*title_and_description))


async def read_once_each[Key, Reading](
    keys: Iterable[Key], read: Callable[[Key], Reading], per_thread_call: int
) -> dict[Key, Reading]:
    readings: dict[Key, Reading] = {}
    for some in batched(dict.fromkeys(keys), per_thread_call, strict=False):
        readings.update(await asyncio.to_thread(_read_each, some, read))
    return readings


def _read_each[Key, Reading](
    keys: tuple[Key, ...], read: Callable[[Key], Reading]
) -> dict[Key, Reading]:
    return {key: read(key) for key in keys}
