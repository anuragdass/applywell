"""The lengths of time a post speaks of, and the figure that counts each one."""

import re
from dataclasses import dataclass, replace

from applywell.schemas.experience import MOST_YEARS
from applywell.services.experience_text import Sentence
from applywell.services.experience_vocabulary import NUMBER_WORDS

_NUMBER = rf"(?:\d{{1,2}}(?:\.\d)?|{'|'.join(NUMBER_WORDS)})"

_AGAIN = rf"(?:\s*\(\s*{_NUMBER}\s*\))?"

MENTION = re.compile(
    r"(?<![a-z])(?P<unit>(?:years|yrs|months|decades|year|yr|month|decade|yoe|(?<=\d)y(?=\+))"
    r"(?:(?![a-z])|(?=(?:of|in|as|experience|exp)\b)))(?:'s?)?|"
    r"(?<![a-z])(?P<fresher>freshers?)(?![a-z'])(?! (?:week|fair|ball)\b)|"
    r"(?<![a-z])(?P<none>no (?:(?:prior|previous|work) )*experience "
    r"(?:is )?(?:required|needed|necessary)|"
    r"no experience(?=[?!,. -]{1,4}no (?:problem|worries))|"
    r"(?:don't|do not) need (?:any )?(?:(?:prior|previous|work) )?experience|"
    r"(?<![a-z] )(?:(?:prior|previous|work) )?experience (?:is )?not (?:required|needed|necessary))"
    r"(?!\s+(?:in|with|of|across)\s+(?:all|both|every|each|any|these|those|the)\b)"
)

SINGULAR_UNITS = ("year", "yr", "month")

_COUNTS_ONE = re.compile(
    rf"(?:\d\s*\+?\s*\)?|\u00bd|\b(?:half|an?|full|solid|{'|'.join(NUMBER_WORDS)}))[\s-]*$"
)

_A_RATE = re.compile(
    r"(?:\b(?:once|twice|times|days?|weeks?|hours?|holiday|leave|salary|pay|bonus)|\d\s*(?:k|lpa)?)"
    r"\s+an?\s*$"
)

_FIGURE = re.compile(
    r"(?<![\d_.,$\u00a3\u20b9/])(?!(?:(?<=level )|(?<=band )|(?<=grade ))\d\s*-)"
    rf"(?:(?<![a-z])|(?<=[a-z]{{3}})(?=\d))(?P<low>{_NUMBER}){_AGAIN}(?:\s*\+)?"
    r"(?:(?:\s*(?P<low_unit>years?|yrs?|months?)'?)?\s*(?P<join>-|~|to|and|or)\s*"
    rf"(?P<high>{_NUMBER}){_AGAIN})?"
    r"(?:\s*\+|[\s-]*plus|\s+or\s+more)?(?:[\s-]*(?:total|overall|combined|relevant)\b)?[\s)\]-]*$"
)

_ONE_YEAR = re.compile(
    r"(?:(?<=least )|(?<=minimum )|(?<=minimum of )|(?<=than )|(?<=requires ))an?\s+$"
)

_FIGURE_AFTER = re.compile(
    rf"\s*(?:of\s+)?(?:\w+\s+)?(?:experience|exp)\b(?:\s+(?:required|needed))?\s*[:-]\s*"
    rf"(?P<low>{_NUMBER})(?:\s*(?:-|to)\s*(?P<high>{_NUMBER}))?(?:\s*\+)?"
)

_AT_MOST = re.compile(
    r"\b(?:up ?to|(?<!no )(?<!not )less than|under|below|max(?:imum)?\.?(?: of)?)\s*$"
)

_FIGURE_WINDOW = 60


@dataclass(frozen=True, slots=True)
class Figure:
    start: int
    end: int
    minimum: float
    maximum: float | None
    labelled: bool = False


def is_singular(mention: re.Match[str]) -> bool:
    return mention["unit"] in SINGULAR_UNITS


def is_a_length(low: str, mention: re.Match[str], sentence: Sentence) -> bool:
    if not is_singular(mention):
        return True
    start = mention.start()
    before = low[max(sentence.start, start - _FIGURE_WINDOW) : start]
    return bool(_COUNTS_ONE.search(before)) and not _A_RATE.search(before)


def figure_beside(low: str, mention: re.Match[str], sentence: Sentence) -> Figure | None:
    start, end = mention.start(), mention.end()
    window = max(sentence.start, start - _FIGURE_WINDOW)
    written = _FIGURE.search(low, window, start)
    if mention["unit"].startswith("decade"):
        return None
    if written is None:
        if one := _ONE_YEAR.search(low, window, start):
            return _built(mention, one.start(), end, 1.0, None)
        after = _FIGURE_AFTER.match(low, end, sentence.end)
        if after is None:
            return None
        most = _value(after["high"]) if after["high"] else None
        labelled = _built(mention, start, after.end(), _value(after["low"]), most)
        return labelled and replace(labelled, labelled=True)
    first = written.start()
    unit = mention["unit"]
    fewest = _years(written["low"], written["low_unit"] or unit)
    most = _years(written["high"], unit) if written["high"] else None
    if written["join"] == "and" and not low[window:first].endswith("between "):
        first = written.start("high") if written["low_unit"] else first
        fewest, most = most or fewest, None
    if written["join"] == "or":
        most = None
    if most is None and _AT_MOST.search(low, window, first):
        fewest, most = 0.0, fewest
    highest = fewest if most is None else most
    return Figure(first, end, fewest, most) if fewest <= highest <= MOST_YEARS else None


def _built(
    mention: re.Match[str], start: int, end: int, fewest: float, most: float | None
) -> Figure | None:
    unit = mention["unit"]
    fewest = _scaled(fewest, unit)
    most = None if most is None else _scaled(most, unit)
    highest = fewest if most is None else most
    return Figure(start, end, fewest, most) if fewest <= highest <= MOST_YEARS else None


def _years(number: str, unit: str) -> float:
    return _scaled(_value(number), unit)


def _scaled(count: float, unit: str) -> float:
    return round(count / 12, 2) if unit.startswith("month") else count


def _value(number: str) -> float:
    return float(NUMBER_WORDS.index(number)) if number in NUMBER_WORDS else float(number)
