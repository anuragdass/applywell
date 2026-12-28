import unicodedata
from enum import StrEnum
from typing import Annotated, Final, Literal, Self, assert_never, get_args
from uuid import UUID

import phonenumbers
import pycountry
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    StringConstraints,
    ValidationInfo,
)
from pydantic_core import PydanticCustomError

from applywell.schemas.career import (
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.jobs import Workplace
from applywell.schemas.profile_text import (
    INVISIBLE_LETTERS,
    NAME_MAX_LENGTH,
    SHORT_NAME_MAX_LENGTH,
    UNCLEANED_FACTOR,
    ProfileModel,
    clean_line,
)
from applywell.schemas.resume_facts import Doubt, DroppedFact

PHONE_MAX_LENGTH = 32
EVIDENCE_MAX_LENGTH = 2000
ROLES_MAX_COUNT = 10
CITIES_MAX_COUNT = 20
COMPANIES_TO_AVOID_MAX_COUNT = 100
_PHONE_PUNCTUATION = " +()./-"


def _require_letter(text: str) -> str:
    if not any(unicodedata.category(character).startswith("L") for character in text):
        raise ValueError("needs at least one letter")
    return text


def _once(entries: tuple[str, ...]) -> tuple[str, ...]:
    first_spellings: dict[str, str] = {}
    for entry in entries:
        first_spellings.setdefault(unicodedata.normalize("NFC", entry.casefold()), entry)
    return tuple(first_spellings.values())


def _in_order(chosen: frozenset[str]) -> list[str]:
    return sorted(chosen)


# One stored form for one set, so that the database can tell an unchanged value.
_STORED_IN_ORDER = PlainSerializer(_in_order)


def _shows(character: str) -> bool:
    return (
        unicodedata.category(character).startswith(("L", "N", "P", "S"))
        and character not in INVISIBLE_LETTERS
    )


def _clean_quote(text: str) -> str:
    # A quote has to stay as the resume text has it, icon-font characters included.
    quote = unicodedata.normalize("NFC", text.strip())
    if any(
        unicodedata.category(character) in ("Cc", "Cs") and character not in "\n\t"
        for character in quote
    ):
        raise ValueError("has characters that cannot be stored")
    if not any(_shows(character) for character in quote):
        raise ValueError("has nothing to read")
    return quote


def _to_e164(text: str, info: ValidationInfo[str | None]) -> str:
    written = clean_line(text)
    if not all(
        character.isdecimal()
        or character in _PHONE_PUNCTUATION
        or unicodedata.category(character) == "Pd"
        for character in written
    ):
        raise PydanticCustomError(
            "phone_characters", "has characters that are not part of a phone number"
        )
    try:
        number = phonenumbers.parse(written, info.context)
    except phonenumbers.NumberParseException:
        raise PydanticCustomError(
            "phone_unreadable", "is not a phone number, or needs a country code"
        ) from None
    if not phonenumbers.is_valid_number(number):
        raise PydanticCustomError("phone_invalid", "is not a valid phone number")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def _assigned_country(code: str) -> str:
    if pycountry.countries.get(alpha_2=code) is None:
        raise ValueError("is not an ISO 3166-1 alpha-2 country code")
    return code


type PersonName = Annotated[
    str,
    StringConstraints(max_length=NAME_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(clean_line),
    AfterValidator(_require_letter),
    Field(max_length=NAME_MAX_LENGTH),
]
type ShortName = Annotated[
    str,
    StringConstraints(max_length=SHORT_NAME_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(clean_line),
    AfterValidator(_require_letter),
    Field(max_length=SHORT_NAME_MAX_LENGTH),
]
type Roles = Annotated[
    tuple[ShortName, ...],
    Field(max_length=ROLES_MAX_COUNT * UNCLEANED_FACTOR),
    AfterValidator(_once),
    # Counted here, because before the entries are checked only the good ones are counted.
    Field(min_length=1, max_length=ROLES_MAX_COUNT),
]
type Cities = Annotated[
    tuple[ShortName, ...],
    Field(max_length=CITIES_MAX_COUNT * UNCLEANED_FACTOR),
    AfterValidator(_once),
    Field(max_length=CITIES_MAX_COUNT),
]
type CompaniesToAvoid = Annotated[
    tuple[ShortName, ...],
    Field(max_length=COMPANIES_TO_AVOID_MAX_COUNT * UNCLEANED_FACTOR),
    AfterValidator(_once),
    Field(max_length=COMPANIES_TO_AVOID_MAX_COUNT),
]
type Level = Literal["intern", "entry", "mid", "senior", "lead", "manager", "director", "executive"]
type CountryCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, to_upper=True),
    AfterValidator(_assigned_country),
]
type PhoneNumber = Annotated[
    str, StringConstraints(max_length=PHONE_MAX_LENGTH), AfterValidator(_to_e164)
]
type Evidence = Annotated[
    str,
    StringConstraints(max_length=EVIDENCE_MAX_LENGTH * UNCLEANED_FACTOR),
    AfterValidator(_clean_quote),
    Field(max_length=EVIDENCE_MAX_LENGTH),
]
type Market = Literal["us", "india"]
type FactSource = Literal["user", "resume"]
type WorkEligibilityKind = Literal["work_eligibility_us", "work_eligibility_india"]
type ResumeQuestion = Literal["resume"]
type JobPreferencesKind = Literal["job_preferences"]
type SkippableKind = WorkEligibilityKind | ResumeQuestion | JobPreferencesKind


def work_eligibility_kind(market: Market) -> WorkEligibilityKind:
    match market:
        case "us":
            return "work_eligibility_us"
        case "india":
            return "work_eligibility_india"
        case _:
            assert_never(market)


class FullName(ProfileModel):
    kind: Literal["full_name"] = "full_name"
    name: PersonName = Field(repr=False)


class Phone(ProfileModel):
    kind: Literal["phone"] = "phone"
    number: PhoneNumber = Field(repr=False)

    @classmethod
    def in_country(cls, number: str, country: str) -> Self:
        return cls.model_validate({"number": number}, context=country)


class Residence(ProfileModel):
    kind: Literal["residence"] = "residence"
    city: ShortName = Field(repr=False)
    region: ShortName | None = Field(default=None, repr=False)
    country: CountryCode = Field(repr=False)


class Markets(ProfileModel):
    kind: Literal["markets"] = "markets"
    markets: Annotated[frozenset[Market], _STORED_IN_ORDER] = Field(repr=False, min_length=1)


class WorkEligibility(ProfileModel):
    kind: WorkEligibilityKind
    authorized: StrictBool = Field(repr=False)
    needs_sponsorship: StrictBool = Field(repr=False)

    @classmethod
    def for_market(cls, market: Market, *, authorized: bool, needs_sponsorship: bool) -> Self:
        return cls(
            kind=work_eligibility_kind(market),
            authorized=authorized,
            needs_sponsorship=needs_sponsorship,
        )


class JobPreferences(ProfileModel):
    kind: JobPreferencesKind = "job_preferences"
    roles: Roles = Field(repr=False)
    levels: Annotated[frozenset[Level], _STORED_IN_ORDER] = Field(default=frozenset(), repr=False)
    workplaces: Annotated[frozenset[Workplace], _STORED_IN_ORDER] = Field(repr=False, min_length=1)
    cities: Cities = Field(default=(), repr=False)
    open_to_relocation: StrictBool = Field(repr=False)
    companies_to_avoid: CompaniesToAvoid = Field(default=(), repr=False)


type _ResumeReadable = (
    FullName
    | Phone
    | Residence
    | Markets
    | Job
    | Education
    | Skill
    | Certification
    | Language
    | Achievement
    | Link
)
type ProposableValue = Annotated[_ResumeReadable, Field(discriminator="kind")]
type FactValue = Annotated[
    _ResumeReadable | WorkEligibility | JobPreferences, Field(discriminator="kind")
]

MARKETS: Final[tuple[Market, ...]] = get_args(Market.__value__)
LEVELS: Final[tuple[Level, ...]] = get_args(Level.__value__)
"""The lowest first."""
WORK_ELIGIBILITY_KINDS: Final = tuple(map(work_eligibility_kind, MARKETS))
JOB_PREFERENCES_KIND: Final[JobPreferencesKind] = "job_preferences"
USER_ONLY_KINDS: Final = (*WORK_ELIGIBILITY_KINDS, JOB_PREFERENCES_KIND)
SINGLE_VALUE_KINDS: Final = ("full_name", "phone", "residence", "markets", *USER_ONLY_KINDS)
RESUME_QUESTION: Final[ResumeQuestion] = "resume"
SKIPPABLE_KINDS: Final = (*USER_ONLY_KINDS, RESUME_QUESTION)


class BasicsForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    full_name: str = Field(default="", repr=False)
    country: str = Field(default="", repr=False)
    city: str = Field(default="", repr=False)
    region: str = Field(default="", repr=False)
    phone_code: str = Field(default="", repr=False)
    phone: str = Field(default="", repr=False)
    markets: tuple[str, ...] = Field(default=(), repr=False)


class WorkEligibilityForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    us_authorized: str = Field(default="", repr=False)
    us_sponsorship: str = Field(default="", repr=False)
    us_later: str = Field(default="", repr=False)
    india_authorized: str = Field(default="", repr=False)
    india_sponsorship: str = Field(default="", repr=False)
    india_later: str = Field(default="", repr=False)

    def answers_for(self, market: Market) -> tuple[str, str]:
        match market:
            case "us":
                return self.us_authorized, self.us_sponsorship
            case "india":
                return self.india_authorized, self.india_sponsorship
            case _:
                assert_never(market)

    def later_for(self, market: Market) -> str:
        match market:
            case "us":
                return self.us_later
            case "india":
                return self.india_later
            case _:
                assert_never(market)


class JobPreferencesForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    roles: str = Field(default="", repr=False)
    levels: tuple[str, ...] = Field(default=(), repr=False)
    companies_to_avoid: str = Field(default="", repr=False)
    workplaces: tuple[str, ...] = Field(default=(), repr=False)
    cities: str = Field(default="", repr=False)
    open_to_relocation: str = Field(default="", repr=False)


class Basics(ProfileModel):
    full_name: FullName
    residence: Residence
    phone: Phone
    markets: Markets


class Fact(ProfileModel):
    id: UUID
    value: FactValue
    source: FactSource
    evidence: str | None = Field(repr=False)
    doubts: tuple[Doubt, ...]
    confirmed_at: AwareDatetime | None
    created_at: AwareDatetime
    updated_at: AwareDatetime


class ConfirmedFact(Fact):
    confirmed_at: AwareDatetime


class SettledFact(ProfileModel):
    """A confirmed value, and the values it had before the person corrected it."""

    value: FactValue = Field(repr=False)
    former_values: tuple[FactValue, ...] = Field(default=(), repr=False)


class ProposedFact(ProfileModel):
    value: ProposableValue
    evidence: Evidence = Field(repr=False)
    doubts: tuple[Doubt, ...] = ()


class ResumeProposals(ProfileModel):
    facts: tuple[ProposedFact, ...]
    dropped: tuple[DroppedFact, ...]


class BasicFact(StrEnum):
    FULL_NAME = "full_name"
    PHONE = "phone"
    RESIDENCE = "residence"
    MARKETS = "markets"


# What setup asks, which stays short however long the work history is.
SETUP_KINDS: Final = (*BasicFact, *USER_ONLY_KINDS)


class MissingBasics(ProfileModel):
    missing: tuple[BasicFact, ...]


class MissingWorkEligibility(ProfileModel):
    missing: tuple[Market, ...]


class SkippedQuestions(ProfileModel):
    kinds: frozenset[SkippableKind]


class WorkEligibilityToAsk(ProfileModel):
    markets: tuple[Market, ...]


class WorkEligibilityQuestions(ProfileModel):
    markets: tuple[Market, ...] = Field(repr=False)
    answers: tuple[WorkEligibility, ...] = Field(repr=False)
    skipped: frozenset[Market]

    def answer_for(self, market: Market) -> WorkEligibility | None:
        kind = work_eligibility_kind(market)
        return next((answer for answer in self.answers if answer.kind == kind), None)

    def can_leave_for_later(self, market: Market) -> bool:
        return len(self.markets) > 1 and self.answer_for(market) is None
