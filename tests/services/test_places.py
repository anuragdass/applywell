import pytest

from applywell.schemas.profile import Residence
from applywell.services.places import home_spellings, place_spellings, place_words


def test_a_country_alone_has_other_names_too() -> None:
    [names] = place_spellings("India")

    assert {"India", "IND"} <= set(names)


def test_a_place_is_written_from_the_city_to_the_country() -> None:
    assert place_words(Residence(city="Pune", country="IN")) == "Pune, India"
    assert (
        place_words(Residence(city="Austin", region="Texas", country="US"))
        == "Austin, Texas, United States"
    )


@pytest.mark.parametrize(
    ("place", "region", "country"),
    [
        ("Austin, Texas, United States", {"Texas", "TX"}, {"United States", "USA"}),
        ("Austin, tx, USA", {"tx", "Texas", "TX"}, {"United States", "USA"}),
        ("Mumbai, Maharashtra, India", {"Maharashtra", "MH"}, {"India", "IND"}),
        ("Kazan, Volga, Russia", {"Volga"}, {"Russia", "Russian Federation", "RUS"}),
    ],
)
def test_a_region_and_a_country_have_other_names(
    place: str, region: set[str], country: set[str]
) -> None:
    _, regions, countries = place_spellings(place)

    assert region <= set(regions)
    assert country <= set(countries)


@pytest.mark.parametrize("country", ["BQ", "SH"])
def test_a_country_with_a_comma_in_its_name_is_one_part(country: str) -> None:
    home = Residence(city="Jamestown", country=country)

    city, names = place_spellings(place_words(home))

    assert city == ("Jamestown",)
    assert names == home_spellings(home).country
    assert "," in names[0]


@pytest.mark.parametrize("place", ["Austin, IN", "Boston, England", "Pune", "Pune, ", ","])
def test_what_names_no_country_stays_as_it_is_written(place: str) -> None:
    written = [part.strip() for part in place.split(",") if part.strip()] or [place]

    assert place_spellings(place) == tuple((part,) for part in written)
