import asyncio
from collections.abc import Iterator, Sequence
from itertools import batched, pairwise

from applywell.schemas.job_places import JobPlaces, PlacedListing, PlacedPosting
from applywell.schemas.jobs import BoardListing
from applywell.schemas.profile import Market
from applywell.services.place_names import Meaning, gazetteer
from applywell.services.place_text import Item, Part, Stretch, split_places

# A thread cannot be stopped, so a cancelled reading ends only between two of these.
_READINGS_PER_THREAD_CALL = 100
_WIDER = ("region", "code")
_MARKET_COUNTRIES: dict[str, Market] = {
    "US": "us",
    "IN": "india",
}


async def place_listing(listing: BoardListing) -> PlacedListing:
    distinct = dict.fromkeys(posting.locations for posting in listing.postings)
    read: dict[tuple[str, ...], JobPlaces] = {}
    for some in batched(distinct, _READINGS_PER_THREAD_CALL, strict=False):
        read.update(await asyncio.to_thread(_read_each, some))
    return PlacedListing(
        postings=tuple(
            PlacedPosting(posting=posting, places=read[posting.locations])
            for posting in listing.postings
        ),
        rejected=listing.rejected,
    )


def _read_each(
    many: tuple[tuple[str, ...], ...],
) -> dict[tuple[str, ...], JobPlaces]:
    return {locations: read_job_places(locations) for locations in many}


def read_job_places(locations: tuple[str, ...]) -> JobPlaces:
    countries: set[str] = set()
    unplaced = not locations
    for text in dict.fromkeys(locations):
        found = tuple(_countries_or_unplaced(text))
        countries.update(country for country in found if country is not None)
        unplaced = unplaced or not found or None in found
    return JobPlaces(
        markets=frozenset(
            market for country, market in _MARKET_COUNTRIES.items() if country in countries
        ),
        has_unplaced_text=unplaced,
    )


def _countries_or_unplaced(text: str) -> Iterator[str | None]:
    for stretch in split_places(text, gazetteer()):
        yield from _countries_in(stretch)


def _countries_in(stretch: Stretch) -> Iterator[str | None]:
    items = [item for part in stretch for item in part.items]
    resolved = [_resolve(items, position) for position in range(len(items))]
    for position in _cities_at_odds_with_their_state(items):
        resolved[position] = None
    for position, state in _lone_state_codes(stretch):
        resolved[position] = resolved[position] or state
    sure = [
        None if item.meaning and item.meaning.kind == "abbreviation" else country
        for item, country in zip(items, resolved, strict=True)
    ]
    position = 0
    for number, part in enumerate(stretch):
        if not part.items and not _says_nothing_of_place(
            part, leads=number == 0 < len(stretch) - 1
        ):
            yield None
        for item in part.items:
            country = resolved[position]
            position += 1
            unconfirmed = item.meaning and item.meaning.kind == "abbreviation"
            yield None if unconfirmed and country not in sure else country


def _says_nothing_of_place(part: Part, *, leads: bool) -> bool:
    return part.is_work_style or (part.is_remote and (leads or part.in_brackets))


def _lone_state_codes(stretch: Stretch) -> Iterator[tuple[int, str]]:
    items = [item for part in stretch for item in part.items]
    if any(item.meaning and item.meaning.kind != "code" for item in items):
        return
    position = 0
    for part in stretch:
        if len(part.items) == 1:
            [item] = part.items
            if item.capital and item.meaning and item.meaning.usual:
                yield position, item.meaning.usual
        position += len(part.items)


def _resolve(items: Sequence[Item], position: int) -> str | None:
    meaning = items[position].meaning
    if meaning is None:
        return None
    countries = meaning.countries
    narrowed = False
    qualifiers = tuple(_qualifiers(items, position, meaning))
    for qualifier in qualifiers:
        usual = frozenset(filter(None, (qualifier.usual,)))
        if both := countries & usual or countries & qualifier.countries:
            countries, narrowed = both, True
    if meaning.kind == "code":
        confirmed = narrowed or meaning.countries == {"US"}
        return next(iter(countries)) if confirmed and len(countries) == 1 else None
    if len(countries) == 1:
        return next(iter(countries))
    if meaning.usual not in countries or _left_open_by_a_code(meaning, qualifiers):
        return None
    return meaning.usual


def _left_open_by_a_code(meaning: Meaning, qualifiers: Sequence[Meaning]) -> bool:
    # "Ontario, CA" may be California: the usual country must not settle what the code leaves open.
    return any(
        qualifier.kind == "code" and len(meaning.countries & qualifier.countries) > 1
        for qualifier in qualifiers
    )


def _qualifiers(items: Sequence[Item], position: int, meaning: Meaning) -> Iterator[Meaning]:
    is_city = meaning.kind == "city"
    if position > 0 and (not is_city or items[position].hyphenated):
        yield from _qualifying(items[position - 1], meaning)
    if position + 1 < len(items):
        after = items[position + 1]
        wider = after.meaning is not None and after.meaning.kind in _WIDER
        if wider or (not is_city and after.hyphenated):
            yield from _qualifying(after, meaning)


def _qualifying(neighbour: Item, meaning: Meaning) -> Iterator[Meaning]:
    named = neighbour.meaning
    if named and not (named.kind == meaning.kind and meaning.kind in ("city", "code")):
        yield named


def _cities_at_odds_with_their_state(items: Sequence[Item]) -> Iterator[int]:
    for position, (first, second) in enumerate(pairwise(items)):
        city, region = first.meaning, second.meaning
        if city is None or region is None or second.hyphenated or city.kind != "city":
            continue
        qualifies = region.kind == "code" or (region.kind == "region" and not items[2:])
        if qualifies and not city.countries & region.countries:
            yield from (position, position + 1)
