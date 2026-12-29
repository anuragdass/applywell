"""Whether an answer is one of the plain ones that go on being true. People describe what passes in
ever new words, so whatever is not known to last is not trusted."""

import re
import tomllib
from collections.abc import Iterable
from functools import cache
from importlib.resources import files
from typing import Final

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.services.application_answers.kept_with_facts import Basis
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
    r"(?:(?:about|around|approximately|up to|at least|less than|more than|over|under|within"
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
_ADDITION: Final = re.compile(
    r"[(\[;]|,(?!\d{2,3}\b|\s*(?:19|20)\d\d\b)"
    r"|\s[-\u2013\u2014|]\s(?!\W?\d[\d.,]*\s?(?:k|lpa|usd|inr)?\s*$)",
    re.IGNORECASE,
)
_PASSING_JOB: Final = re.compile(
    r"\b(?:currently|on (?:\w+ ){0,3}leave|(?:maternity|paternity|parental) (?:leave|cover)"
    r"|sabbatical|furlough\w*|leaving|last (?:working )?day|(?:on|under|serving|in) (?:my )?notice"
    r"|notice period|resigned|unemployed|jobless|not (?:employed|working)|no longer|looking"
    r"|between jobs|laid off|redundan\w+|interim|acting|temporar\w+|ends|ending)\b"
    r"|^\W*(?:no|none|nil|nothing|n/?a|not applicable)\W*$",
    re.IGNORECASE,
)
_PASSING_STUDY: Final = re.compile(
    r"\b(?:currently|expected|anticipated|awaiting|pending|ongoing|studying|student|candidate"
    r"|enrolled|incomplete|unfinished|yet|not (?:completed|finished)|completing|finishing|appearing"
    r"|results?|deferred|due|will|plann\w+|(?:first|second|third|fourth|fifth|\d(?:st|nd|rd|th))"
    r" (?:year|semester|term))\b",
    re.IGNORECASE,
)
_MORE_THAN_A_PLACE: Final = re.compile(
    r"[(\[]|\b(?:in|for|at|but|then|from|to|now|currently|still|temporar\w+|travel\w*|stay(?:ing)?"
    r"|visit(?:ing)?|mov(?:e|es|ing)|relocat\w+|sublet\w*|sublease\w*|lease|plan(?:s|ned|ning)?"
    r"|ends|ending|between|(?:day|week|month|year)s?)\b",
    re.IGNORECASE,
)
_BETWEEN_PLACES: Final = re.compile(r"[,;/|]|\s[-\u2013\u2014]\s")


class _PlainWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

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


def is_plain(said: str, basis: Basis) -> bool:
    match basis.part:
        case "home":
            return _is_only_a_place(said)
        case "notice":
            words = plain_words(said)
            return words.isdecimal() or not _PLAIN_NOTICE.sub("", words).strip()
        case "job":
            itself = without_legal_form(said)
            return not (_ADDITION.search(itself) or _PASSING_JOB.search(itself))
        case "study":
            return not (_ADDITION.search(said) or _PASSING_STUDY.search(said))
        case "permission":
            known = _listed().permission | _nationalities()
        case "certificate":
            known = _listed().certificate | _single_words(CREDENTIALS)
        case "situation":
            known = _listed().situation
        case "experience" | "skill":
            known = _listed().skill
        case "languages" | "language":
            known = _listed().language | _single_words(known_languages())
        case "name" | "link" | "age" | "nothing":
            return True
    asked = (basis.about or "").split()
    return all(
        word.isdecimal() or word in known or word in asked for word in plain_words(said).split()
    )


def _is_only_a_place(said: str) -> bool:
    """What follows the first name has to be a place that is known."""
    if _MORE_THAN_A_PLACE.search(said):
        return False
    _, *around = _BETWEEN_PLACES.split(said)
    names = (
        " ".join(word for word in plain_words(one).split() if not word.isdecimal())
        for one in around
    )
    return all(not name or name in _known_places() for name in names)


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
def _nationalities() -> frozenset[str]:
    return _listed().nationalities | _single_words(country_names().values())


def _single_words(names: Iterable[str]) -> frozenset[str]:
    return frozenset(word for name in names for word in plain_words(name).split())


@cache
def _listed() -> _PlainWords:
    listed = files(__package__).joinpath("plain_answers.toml")
    return _PlainWords.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
