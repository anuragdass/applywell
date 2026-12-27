import pytest

from applywell.schemas.jobs import Workplace
from applywell.services.job_traits.workplaces import read_workplaces


@pytest.mark.parametrize(
    ("places", "stated", "workplaces"),
    [
        (("Pune",), "onsite", ("onsite",)),
        (("Remote - US",), None, ("remote",)),
        (("US Remote", "Canada (Remote)"), None, ("remote",)),
        (("Remote (United States | Canada)",), None, ("remote",)),
        (("Denver, CO - Hybrid",), None, ("hybrid",)),
        (("Pune (On-site)",), None, ("onsite",)),
        (("Pune, in office",), None, ("onsite",)),
        (("Hybrid or Remote",), None, ("remote", "hybrid")),
        (("Remote",), "hybrid", ("remote", "hybrid")),
    ],
)
def test_the_field_and_the_places_together_state_the_workplace(
    places: tuple[str, ...], stated: Workplace | None, workplaces: tuple[Workplace, ...]
) -> None:
    assert read_workplaces("Gardener", places, stated) == workplaces


@pytest.mark.parametrize(
    "places",
    [(), ("Pune",), ("Remote", "Pune"), ("Remote or Mississauga",), ("Remote | New York",)],
)
def test_a_place_without_a_word_on_it_leaves_the_workplace_open(places: tuple[str, ...]) -> None:
    assert read_workplaces("Gardener", places, None) == ()


@pytest.mark.parametrize(
    "place", ["Remote-Friendly", "Austin (remote possible)", "Austin - not remote", "No remote"]
)
@pytest.mark.parametrize("stated", [None, "onsite"])
def test_a_hedged_or_denied_workplace_states_nothing(place: str, stated: Workplace | None) -> None:
    assert read_workplaces("Gardener", (place,), stated) == ()


@pytest.mark.parametrize(
    ("title", "workplaces"),
    [
        ("Gardener (Remote)", ("remote",)),
        ("Gardener - Hybrid", ("hybrid",)),
        ("Gardener, 100% Remote", ("remote",)),
        ("Remote Sensing Engineer", ()),
        ("Hybrid Cloud Architect", ()),
        ("Engineer, Remote Browser Isolation", ()),
    ],
)
def test_a_title_counts_only_where_a_part_of_it_says_nothing_else(
    title: str, workplaces: tuple[Workplace, ...]
) -> None:
    assert read_workplaces(title, ("Pune",), None) == workplaces
