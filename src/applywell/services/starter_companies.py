import tomllib
from functools import cache
from importlib.resources import files

from applywell.schemas.starter_companies import StarterCompany, StarterCompanyList


@cache
def starter_companies() -> tuple[StarterCompany, ...]:
    listed = files(__package__).joinpath("starter_companies.toml")
    return parse_starter_companies(listed.read_text(encoding="utf-8"))


def parse_starter_companies(text: str) -> tuple[StarterCompany, ...]:
    return StarterCompanyList.model_validate(tomllib.loads(text)).companies
