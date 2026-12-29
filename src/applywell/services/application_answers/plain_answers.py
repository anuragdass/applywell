"""Whether an answer is one of the plain ones that go on being true. People describe what passes in
ever new words, so whatever is not known to last is not trusted."""

import re
import tomllib
from collections.abc import Collection, Iterable, Mapping, Sequence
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
from applywell.services.countries import country_names, iso_countries
from applywell.services.place_names import fold, gazetteer, words_of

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
_UNIT_AFTER_A_NUMBER: Final = re.compile(r"(?<=\d)(?=(?:k|m|lpa|yrs?|years?|months?)\b)")
_NOW_AND_LATER: Final = re.compile(
    r"\bnow (?:or|and|nor) (?:(?:at|any|some|time|in|the) )*(?:future|later)\b"
)
_YES_NOW: Final = re.compile(r"^(yes(?: (?!not?\b)\w+)*) now$")
_NOT_AT_PRESENT: Final = re.compile(
    r"\b(?:not?|none)\b.*\bcurrent(?:ly)?\b|\bcurrent(?:ly)?\b.*\b(?:not?|none)\b"
)
# "Over" by itself is no pay, and neither is "after".
_COMPARED_WITH_A_NUMBER: Final = re.compile(
    r"\b(?:over|above|under|below|(?:not? )?(?:more|less) than) (?=(?:[a-z]{1,3} )?\d)"
    r"|\bor (?:more|less|over|above|under|below)\b"
    r"|\b(?:before|after|pre) tax(?:es)?\b"
)
_POSTCODE: Final = re.compile(
    r"\b(?:[a-z]{1,2}\d[a-z\d]? ?\d[a-z]{2}|[a-z]\d[a-z] ?\d[a-z]\d"
    r"|[a-z]\d[\dw] ?(?=[a-z]*\d)[a-z\d]{4})\b"
)
_ROOM: Final = (
    r"(?:(?:apt|apartment|unit|suite|flat|floor|sector|block) (?:\d+ ?[a-z]?|[a-z] ?\d*)"
    r"|\d+(?:st|nd|rd|th) floor)"
)
_STREET_ADDRESS: Final = re.compile(
    r"(?!.*\b(?:the|my|an?|at|on|in|more|from|near|by|for|to|with|friends?|hotel|hostel|airbnb"
    r"|temp(?:orar(?:y|ily))?|sublet|housing|rental"
    r"|(?:day|week|month|mo|year|night|hour|hr|minute|min|mile|km)s?)\b)"
    r"\d+[a-z]? (?:\w+ )*?(?:broadway|\w+ (?:street|st|avenue|ave|road|rd|drive|dr|lane|ln"
    r"|boulevard|blvd|court|ct|terrace|square|circle|parkway|pkwy|highway|hwy|way|close|place|pl"
    r"|crescent|gardens|grove))"
    rf"(?: (?:[nsew]|[ns][ew]|north|south|east|west))?(?: (?:{_ROOM}|\d+ ?[a-z]?))?|{_ROOM}"
    r"|p ?o box \d+"
)
_A_PART_DONE: Final = re.compile(
    r"(?<![\d.])\d{1,2}\s*(?:completed\s+)?(?:/|-|(?:out\s+)?of)\s*\d{1,2}(?!\.?\d)"
    r"|\d\s*%.*\bcompleted\b|\bcompleted\s+[\d.]+\s*%",
    re.IGNORECASE,
)
_POSTCODE_IN_DIGITS: Final = re.compile(r"\b\d{5,6}(?:[- ]\d{4})?\b")
_IN_A_COURSE_OF: Final = re.compile(
    r"^in\b.*\b(?:school|college|university|education|degree|diploma)\b"
)
_SIGN_BETWEEN: Final = re.compile(r"[<>+\u2190-\u21ff]")
_BETWEEN_PARTS: Final = re.compile(r"[,;/|]|\s[-\u2013\u2014]\s")


class _PlainWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    home: frozenset[str]
    job: frozenset[str]
    pay: frozenset[str]
    study: frozenset[str]
    courses: frozenset[str]
    fields: frozenset[str]
    words_like_codes: frozenset[str]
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
            return _has_only(listed.pay, _COMPARED_WITH_A_NUMBER.sub(" ", words)) or _has_only(
                listed.job, _without(named, plain_words(without_legal_form(said)))
            )
        case "study":
            rest = _without(named, words)
            known = listed.study | listed.courses | listed.fields
            return not _is_studying(said, words, rest) and _has_only(known, rest)
        case "permission":
            words = _YES_NOW.sub(r"\1", _NOW_AND_LATER.sub("", words))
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
    known |= frozenset((basis.about or "").split())
    return _NOT_AT_PRESENT.search(words) is None and _has_only(known, words)


def _has_only(known: Collection[str], words: str) -> bool:
    return all(word.isdecimal() or word in known for word in words.split())


def _without(names: Iterable[str], words: str) -> str:
    longest_first = sorted(map(re.escape, names), key=len, reverse=True)
    return re.sub(rf"\b(?:{'|'.join(longest_first)})\b", "", words) if longest_first else words


def _is_only_a_place(said: str, named: Collection[str]) -> bool:
    """Every part of it has to be a place that is known."""
    names = _names_of_places() | {fold(name) for name in named}
    written = said.replace(".", "").replace("&", " and ")
    return all(_is_one_place(part, names) for part in _BETWEEN_PARTS.split(written))


def _is_one_place(said: str, names: frozenset[str]) -> bool:
    part = fold(plain_words(said))
    words = [word for word in _POSTCODE.sub("", part).split() if not word.isdecimal()]
    named, place = " ".join(words), " ".join(words).removeprefix("the ")
    return (
        _STREET_ADDRESS.fullmatch(part) is not None
        or not names.isdisjoint((named, place))
        or place in _codes_of_places()
        or _has_only(_listed().home, place)
        or (
            not _joins_places(said)
            and any(
                (not end or " ".join(words[:end]) in names)
                and _are_states_or_countries(words[end:])
                for end in range(len(words))
            )
        )
    )


def _joins_places(said: str) -> bool:
    """ "Dallas or Oklahoma" and "India -> Canada", unlike "Portland OR 97201"."""
    words = said.split()
    return _SIGN_BETWEEN.search(said) is not None or any(
        word.casefold() in _listed().words_like_codes and not _is_a_code(words, place)
        for place, word in enumerate(words)
    )


def _is_a_code(words: Sequence[str], place: int) -> bool:
    """ "Portland OR USA" and "Toronto ON Canada", unlike "Austin or US", "Dallas OR Oklahoma" and
    "Dallas in 2027"."""
    before, code = [word.casefold() for word in words[:place]], words[place]
    after = " ".join(words[place + 1 :]).casefold()
    without_postcode = _POSTCODE_IN_DIGITS.sub("", _POSTCODE.sub("", after)).split()
    if not without_postcode:
        return True
    country = _countries().get(tuple(without_postcode))
    if country is None:
        return False
    return " ".join(without_postcode) != after or (
        f"{country}-{code}" in _codes_of_regions()
        and not " ".join(words[:place]).isupper()
        and not _is_a_state_or_country(before)
    )


def _are_states_or_countries(words: Sequence[str]) -> bool:
    return not words or any(
        _is_a_state_or_country(words[:end]) and _are_states_or_countries(words[end:])
        for end in range(1, len(words) + 1)
    )


def _is_a_state_or_country(words: Sequence[str]) -> bool:
    known = gazetteer()
    meaning = known.names.get(tuple(words))
    return " ".join(words) in known.codes or (meaning is not None and meaning.kind != "city")


@cache
def _names_of_places() -> frozenset[str]:
    return frozenset(
        (
            *(plain_words(" ".join(words)) for words in gazetteer().names),
            *(fold(plain_words(region.name)) for region in _regions()),
        )
    )


@cache
def _codes_of_places() -> frozenset[str]:
    return frozenset(
        (
            *gazetteer().codes,
            *(plain_words(region.code.partition("-")[2]) for region in _regions()),
        )
    )


@cache
def _codes_of_regions() -> frozenset[str]:
    return frozenset(region.code for region in _regions())


@cache
def _countries() -> Mapping[tuple[str, ...], str]:
    return {
        words_of(name): one.alpha_2
        for one in iso_countries()
        for name in (one.name, one.common_name, one.official_name, one.alpha_2, one.alpha_3)
        if name
    }


@cache
def _regions() -> tuple[_Region, ...]:
    return tuple(_Region.model_validate(one) for one in pycountry.subdivisions)


def _is_studying(said: str, words: str, rest: str) -> bool:
    """The rest is without the names that the profile holds."""
    return (
        _is_a_part_done(said, words)
        or any(_IN_A_COURSE_OF.search(plain_words(part)) for part in _BETWEEN_PARTS.split(said))
        or _still_studying().search(rest) is not None
    )


def _is_a_part_done(said: str, words: str) -> bool:
    """ "BSc 3/4", unlike a grade by itself."""
    named = {word for word in words.split() if not word.isdecimal()} - {"gpa", "of", "out"}
    return bool(named) and any(
        _A_PART_DONE.search(part) and "gpa" not in part.casefold()
        for part in re.split("[,;]", said)
    )


@cache
def _still_studying() -> re.Pattern[str]:
    """ "In high school", "BA, in an MBA", and a year that the profile does not hold."""
    listed = _listed()
    courses = "|".join(sorted(listed.courses))
    return re.compile(
        r"^in (?=\w)|\b(?:19|20)\d\d\b|\bin +\d"
        r"|\bin +(?:(?!from\b)\w+ +)*(?:school|college|university)\b"
        rf"|\bin +(?:(?:an?|my|the) +)?(?:{courses})\b"
        r"|\b(?:under|post)graduate\b(?! (?:degree|diploma)\b)"
    )


@cache
def _words_of_regions() -> frozenset[str]:
    return frozenset(
        word
        for words, meaning in gazetteer().names.items()
        if meaning.kind != "city"
        for word in words
    ) | _single_words(region.name for region in _regions() if region.code.startswith("US-"))


@cache
def _nationalities() -> frozenset[str]:
    return _listed().nationalities | _single_words(country_names().values())


def _single_words(names: Iterable[str]) -> frozenset[str]:
    return frozenset(word for name in names for word in plain_words(name).split())


@cache
def _listed() -> _PlainWords:
    listed = files(__package__).joinpath("plain_answers.toml")
    return _PlainWords.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
