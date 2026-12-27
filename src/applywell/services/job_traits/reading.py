from applywell.schemas.job_traits import JobTraits
from applywell.schemas.jobs import Workplace
from applywell.services.job_traits.cities import read_cities
from applywell.services.job_traits.levels import read_levels
from applywell.services.job_traits.workplaces import read_workplaces


def read_job_traits(
    title: str, locations: tuple[str, ...], workplace: Workplace | None
) -> JobTraits:
    return JobTraits(
        levels=read_levels(title),
        workplaces=read_workplaces(title, locations, workplace),
        cities=read_cities(locations),
    )
