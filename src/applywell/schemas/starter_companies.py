import unicodedata
from collections import defaultdict
from collections.abc import Callable, Hashable
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    ModelWrapValidatorHandler,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from applywell.schemas.job_boards import JobBoardAddress, JobBoardModel

type Market = Literal["us", "india"]

CompanyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

_IGNORED_IN_NAMES = ("P", "Z", "C")


def company_name_key(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", name).casefold())
    kept: list[str] = []
    after_latin = False
    for character in decomposed:
        category = unicodedata.category(character)
        # Marks are accents on Latin letters, but tell letters apart in scripts such as Devanagari.
        if category.startswith("M") and after_latin:
            continue
        after_latin = unicodedata.name(character, "").startswith("LATIN")
        if not category.startswith(_IGNORED_IN_NAMES):
            kept.append(character)
    return "".join(kept) or decomposed


class StarterCompany(JobBoardModel):
    company: CompanyName
    address: JobBoardAddress
    markets: tuple[Market, ...] = Field(min_length=1)

    @field_validator("markets")
    @classmethod
    def refuse_a_repeated_market(cls, markets: tuple[Market, ...]) -> tuple[Market, ...]:
        if len(set(markets)) != len(markets):
            raise ValueError("a market is repeated")
        return markets

    @model_validator(mode="wrap")
    @classmethod
    def name_a_faulty_entry(cls, entry: object, validate: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return validate(entry)
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}"
                for problem in error.errors(include_url=False)
            )
            match entry:
                case {"company": str(company)}:
                    raise ValueError(f"company {company!r}: {problems}") from error
            raise


class StarterCompanyList(JobBoardModel):
    companies: tuple[StarterCompany, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def refuse_duplicate_companies_and_boards(self) -> Self:
        _refuse_shared("company name", self.companies, lambda it: company_name_key(it.company))
        _refuse_shared("job board", self.companies, lambda it: it.address)
        return self


def _refuse_shared(
    kind: str,
    entries: tuple[StarterCompany, ...],
    key: Callable[[StarterCompany], Hashable],
) -> None:
    sharers: defaultdict[Hashable, list[str]] = defaultdict(list)
    for entry in entries:
        sharers[key(entry)].append(entry.company)
    shared = [" and ".join(map(repr, names)) for names in sharers.values() if len(names) > 1]
    if shared:
        raise ValueError(f"repeated {kind}, shared by {', '.join(shared)}")
