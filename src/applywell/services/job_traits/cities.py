import tomllib
from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from functools import cache
from importlib.resources import files
from types import MappingProxyType

from applywell.schemas.job_traits import CityAreas
from applywell.services.place_names import gazetteer, words_of
from applywell.services.place_text import Item, Stretch, split_places

# Behind a city they only repeat which part of the world it lies in.
_SALES_REGIONS = frozenset({("amer",), ("apac",), ("emea",)})


@cache
def _areas_of_name() -> Mapping[tuple[str, ...], frozenset[str]]:
    listed = files(__package__).joinpath("city_areas.toml")
    table = CityAreas.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
    areas: defaultdict[tuple[str, ...], set[str]] = defaultdict(set)
    for area, names in table.areas.items():
        for name in names:
            areas[words_of(name)].add(area)
    return MappingProxyType({name: frozenset(found) for name, found in areas.items()})


def read_cities(places: Sequence[str]) -> tuple[str, ...] | None:
    """The areas that the places lie in, or None where one of them names no known city."""
    found: set[str] = set()
    for place in places:
        stretches = split_places(place, gazetteer())
        if not stretches:
            return None
        for stretch in stretches:
            areas = _areas_in(stretch)
            if not areas:
                return None
            found |= areas
    return tuple(sorted(found)) or None


def _areas_in(stretch: Stretch) -> frozenset[str]:
    items = [item for part in stretch for item in part.items if item.name not in _SALES_REGIONS]
    if any(item.meaning is None for item in items):
        return frozenset()
    return frozenset(area for item in items for area in _areas_of(item))


def _areas_of(item: Item) -> Iterator[str]:
    areas = _areas_of_name().get(item.name)
    if areas is not None:
        yield from areas
    elif item.meaning is not None and item.meaning.kind == "city":
        yield " ".join(item.name)
