import tomllib
from importlib.resources import files

import pytest

from applywell.schemas.job_traits import CityAreas
from applywell.services import job_traits
from applywell.services.job_traits.cities import read_cities


@pytest.mark.parametrize(
    ("places", "cities"),
    [
        (("Pune, Maharashtra, India",), ("Pune",)),
        (("Bangalore, IND",), ("Bengaluru",)),
        (("Gurgaon", "Noida"), ("Delhi NCR",)),
        (("San Francisco, CA; New York, NY",), ("New York", "San Francisco Bay Area")),
        (("US-CA-Menlo Park",), ("San Francisco Bay Area",)),
        (("Hub - Seattle",), ("Seattle",)),
        (("Washington, DC",), ("Washington DC",)),
        (("Remote - Chicago",), ("Chicago",)),
        (("Denver, Colorado, United States, AMER",), ("Denver",)),
        (("Arlington, VA",), ("Dallas", "Washington DC")),
        (("Pittsburgh, PA",), ("pittsburgh",)),
    ],
)
def test_each_place_is_read_as_the_area_it_lies_in(
    places: tuple[str, ...], cities: tuple[str, ...]
) -> None:
    assert read_cities(places) == cities


@pytest.mark.parametrize(
    "places",
    [
        (),
        ("",),
        ("Remote",),
        ("India",),
        ("California",),
        ("APAC",),
        ("Zzyzx Springs",),
        ("Pune", "India"),
        ("Pune; Zzyzx Springs",),
        ("Pune, Zzyzx Springs",),
        ("San Francisco, CA • United States",),
    ],
)
def test_one_place_without_a_known_city_leaves_the_cities_open(places: tuple[str, ...]) -> None:
    assert read_cities(places) is None


def test_every_name_of_an_area_is_recognised_in_a_posting() -> None:
    listed = files(job_traits).joinpath("city_areas.toml").read_text(encoding="utf-8")
    table = CityAreas.model_validate(tomllib.loads(listed))

    for area, names in table.areas.items():
        for name in names:
            assert area in (read_cities((name,)) or ()), name
