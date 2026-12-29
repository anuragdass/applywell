"""Whether an answer is one of the plain ones that go on being true. People describe what passes in
ever new words, so whatever is not known to last is not trusted."""

import re
import tomllib
from collections.abc import Collection, Iterable, Sequence
from functools import cache
from importlib.resources import files
from typing import Final

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.schemas.profile import ConfirmedFact
from applywell.services.application_answers.kept_with_facts import Basis, names_in_the_profile
from applywell.services.application_answers.names_asked_about import CREDENTIALS, known_languages
from applywell.services.application_answers.wording import plain_words
from applywell.services.company_names import without_legal_form
from applywell.services.countries import country_names
from applywell.services.place_names import gazetteer

_NUMBER: Final = (
    r"(?:\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|thirty"
    r"|sixty|ninety|(?:a )?couple(?: of)?)"
)
_LENGTH_OF_NOTICE: Final = (
    r"(?:(?:about|around|approximately|up to|at least|less than|fewer than|more than|longer than"
    r"|over|under|within"
    r"|between|from|minimum|min|maximum|max) )*"
    rf"{_NUMBER}(?: (?:(?:to|or|and) )?{_NUMBER})?"
    r" (?:(?:calendar|working|business|full) )?(?:day|week|month|year)s?"
    r"(?: or (?:less|more)| (?:minimum|min|maximum|max))?"
)
_NAME_OF_NOTICE: Final = r"notice(?: period)?"
_PLAIN_NOTICE: Final = re.compile(
    r"\b(?:"
    + "|".join(
        (
            rf"(?:(?:i (?:have|need|must give|give)|(?:my )?{_NAME_OF_NOTICE}(?: is| of)?|it is) )?"
            rf"{_LENGTH_OF_NOTICE}(?: s)?(?: (?:of )?{_NAME_OF_NOTICE})?(?: required)?",
            r"(?:(?:i am|i can|can) )?(?:(?:available|start|join) )?"
            r"(?:immediate(?:ly)?|asap|right away|straight away|at once|any ?time)"
            r"(?: (?:available|joiner|joining|start))?",
            rf"(?:i have )?no {_NAME_OF_NOTICE}(?: (?:required|needed))?",
            rf"i do not have an? {_NAME_OF_NOTICE}",
            r"(?:as )?per (?:the |my )?(?:company|contract)(?: policy)?",
            rf"(?:standard|contractual|statutory)(?: {_NAME_OF_NOTICE})?",
            r"not (?:applicable|required)|none|no|nil|zero|na|n a|yes|flexible|negotiable",
        )
    )
    + r")\b"
)
# "In high school", and a year that the profile does not hold.
_STILL_STUDYING: Final = re.compile(r"^in (?=\w)|\b(?:19|20)\d\d\b")
_UNIT_AFTER_A_NUMBER: Final = re.compile(r"(?<=\d)(?=(?:k|lpa|yrs?|years?|months?)\b)")
_NOW_AND_LATER: Final = re.compile(
    r"\bnow (?:or|and|nor) (?:(?:at|any|some|time|in|the) )*(?:future|later)\b"
)
_BETWEEN_PLACES: Final = re.compile(r"[,;/|]|\s[-\u2013\u2014]\s")


class _PlainWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    home: frozenset[str]
    job: frozenset[str]
    pay: frozenset[str]
    study: frozenset[str]
    permission: frozenset[str]
    nationalities: frozenset[str]
    certificate: frozenset[str]
    situation: frozenset[str]
    skill: frozenset[str]
    language: frozenset[str]


class _Region(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    code: str
    name: str


def is_plain(said: str, basis: Basis, facts: Sequence[ConfirmedFact]) -> bool:
    listed, named = _listed(), names_in_the_profile(basis, facts)
    words = _UNIT_AFTER_A_NUMBER.sub(" ", plain_words(said))
    match basis.part:
        case "home":
            return _is_only_a_place(said, named)
        case "notice":
            return words.isdecimal() or not _PLAIN_NOTICE.sub("", words).strip()
        case "job":
            return _has_only(listed.pay, words) or _has_only(
                listed.job, _without(named, plain_words(without_legal_form(said)))
            )
        case "study":
            rest = _without(named, words)
            return _STILL_STUDYING.search(rest) is None and _has_only(listed.study, rest)
        case "permission":
            words = _NOW_AND_LATER.sub("", words)
            known = listed.permission | _nationalities()
        case "certificate":
            known = listed.certificate | _single_words(CREDENTIALS) | _words_of_regions()
        case "situation":
            known = listed.situation | _words_of_regions()
        case "experience" | "skill":
            words = _without(named, words)
            known = listed.skill
        case "languages" | "language":
            known = listed.language | _single_words(known_languages())
        case "name" | "link" | "age" | "nothing":
            return True
    return _has_only(known | frozenset((basis.about or "").split()), words)


def _has_only(known: Collection[str], words: str) -> bool:
    return all(word.isdecimal() or word in known for word in words.split())


def _without(names: Iterable[str], words: str) -> str:
    longest_first = sorted(map(re.escape, names), key=len, reverse=True)
    return re.sub(rf"\b(?:{'|'.join(longest_first)})\b", "", words) if longest_first else words


def _is_only_a_place(said: str, named: Collection[str]) -> bool:
    """Every part of it has to be a place that is known."""
    parts = (
        " ".join(word for word in plain_words(one).split() if not word.isdecimal())
        for one in _BETWEEN_PLACES.split(said.replace(".", ""))
    )
    return all(
        not part or part in named or part in _known_places() or _has_only(_listed().home, part)
        for part in parts
    )


@cache
def _known_places() -> frozenset[str]:
    known = gazetteer()
    regions = [_Region.model_validate(one) for one in pycountry.subdivisions]
    return frozenset(
        (
            *(plain_words(" ".join(words)) for words in known.names),
            *known.codes,
            *(plain_words(region.name) for region in regions),
            *(plain_words(region.code.partition("-")[2]) for region in regions),
        )
    )


@cache
def _words_of_regions() -> frozenset[str]:
    return frozenset(
        word
        for words, meaning in gazetteer().names.items()
        if meaning.kind != "city"
        for word in words
    )


@cache
def _nationalities() -> frozenset[str]:
    return _listed().nationalities | _single_words(country_names().values())


def _single_words(names: Iterable[str]) -> frozenset[str]:
    return frozenset(word for name in names for word in plain_words(name).split())


@cache
def _listed() -> _PlainWords:
    listed = files(__package__).joinpath("plain_answers.toml")
    return _PlainWords.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
