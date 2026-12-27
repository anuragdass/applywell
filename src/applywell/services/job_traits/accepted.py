from itertools import chain

from applywell.schemas.job_traits import AcceptedTraits
from applywell.schemas.jobs import WORKPLACES
from applywell.schemas.profile import LEVELS, JobPreferences, Level
from applywell.services.job_traits.cities import read_cities
from applywell.services.job_traits.levels import read_levels


def accepted_traits(preferences: JobPreferences | None) -> AcceptedTraits:
    if preferences is None:
        return AcceptedTraits()
    return AcceptedTraits(
        levels=_accepted_levels(preferences),
        workplaces=tuple(one for one in WORKPLACES if one in preferences.workplaces),
        cities=_accepted_cities(preferences),
    )


def unknown_cities(preferences: JobPreferences | None) -> tuple[str, ...]:
    """The named cities that keep the choice of cities from being used."""
    if preferences is None or preferences.open_to_relocation:
        return ()
    return tuple(city for city in preferences.cities if read_cities((city,)) is None)


def _accepted_levels(preferences: JobPreferences) -> tuple[Level, ...]:
    if not preferences.levels:
        return ()
    of_roles = chain.from_iterable(map(read_levels, preferences.roles))
    accepted = preferences.levels.union(of_roles)
    return tuple(level for level in LEVELS if level in accepted)


def _accepted_cities(preferences: JobPreferences) -> tuple[str, ...]:
    if preferences.open_to_relocation or unknown_cities(preferences):
        return ()
    return read_cities(preferences.cities) or ()
