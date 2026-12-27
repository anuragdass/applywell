from applywell.schemas.jobs import Workplace
from applywell.schemas.profile import JobPreferences, Level


def preferring(
    *roles: str,
    levels: tuple[Level, ...] = (),
    workplaces: tuple[Workplace, ...] = ("remote", "hybrid", "onsite"),
    cities: tuple[str, ...] = (),
    moves: bool = False,
) -> JobPreferences:
    return JobPreferences(
        roles=roles or ("Gardener",),
        levels=frozenset(levels),
        workplaces=frozenset(workplaces),
        cities=cities,
        open_to_relocation=moves,
    )
