import pytest

from applywell.schemas.job_traits import AcceptedTraits
from applywell.services.job_traits import accepted_traits, unknown_cities
from tests.services.job_traits.preferring import preferring


def test_without_preferences_everything_is_accepted() -> None:
    assert accepted_traits(None) == AcceptedTraits()
    assert unknown_cities(None) == ()


def test_a_level_in_a_wanted_role_is_accepted_beside_the_chosen_ones() -> None:
    accepted = accepted_traits(preferring("Lead Gardener", "Gardener", levels=("mid",)))

    assert accepted.levels == ("mid", "lead")


def test_a_level_in_a_wanted_role_alone_chooses_none() -> None:
    assert accepted_traits(preferring("Lead Gardener")).levels == ()


def test_the_chosen_workplaces_are_accepted() -> None:
    accepted = accepted_traits(preferring(workplaces=("onsite", "remote")))

    assert accepted.workplaces == ("remote", "onsite")


@pytest.mark.parametrize(
    ("cities", "moves", "accepted", "unknown"),
    [
        (("Gurgaon", "Bangalore"), False, ("Bengaluru", "Delhi NCR"), ()),
        (("Gurgaon",), True, (), ()),
        (("Gurgaon", "Zzyzx"), False, (), ("Zzyzx",)),
        (("Gurgaon", "Zzyzx"), True, (), ()),
        ((), False, (), ()),
    ],
)
def test_cities_count_when_all_are_known_and_the_person_stays(
    cities: tuple[str, ...], moves: bool, accepted: tuple[str, ...], unknown: tuple[str, ...]
) -> None:
    preferences = preferring(cities=cities, moves=moves)

    assert accepted_traits(preferences).cities == accepted
    assert unknown_cities(preferences) == unknown
