"""Whether a piece of a page says a date and nothing else, as the end of a job's line does."""

import re
import unicodedata

_MONTHS_AND_SEASONS = (
    "jan january feb february mar march apr april may jun june jul july aug august sep sept "
    "september oct october nov november dec december spring summer autumn fall winter"
)
_WORDS_OF_A_DATE = frozenset(
    f"{_MONTHS_AND_SEASONS} present current currently now ongoing today date till to until since "
    "from onward onwards expected graduated issued class of in st nd rd th q".split()
)
_WORD = re.compile(r"[^\W\d_]+")
_NUMBER = re.compile(r"\d+")
_YEAR = re.compile(r"(?:19|20)\d\d")
_SHORT_DAY_OR_MONTH = 2
_NAMES = "|".join(_MONTHS_AND_SEASONS.split())
# A year, "Jun '19" or "06/19". A bare two-digit number is none of these.
_UNMISTAKABLE = re.compile(
    rf"(?<!\d)(?:19|20)\d\d(?!\d)"
    rf"|\b(?:{_NAMES})\b\.?\s*['\u2018\u2019]\s*\d\d(?!\d)"
    rf"|(?<![\d/.])0[1-9]/\d\d(?![\d/.])"
)


# A date, a dash or "to", and another date or a word for today.
_RANGE = re.compile(
    rf"(?:{_UNMISTAKABLE.pattern})\s*(?:[-\u2013\u2014]|\bto\b)\s*"
    rf"(?:(?:{_NAMES}|till)\b\.?\s*|\d\d?[/.])*"
    rf"(?:{_UNMISTAKABLE.pattern}|(?:present|current|now|today|date)\b)"
)


def holds_a_date_range(text: str) -> bool:
    return bool(_RANGE.search(_plain(text)))


def says_only_a_date(text: str) -> bool:
    plain = _plain(text)
    if not _UNMISTAKABLE.search(plain):
        return False
    # Any other word or longer number makes it an address, a telephone number or a sentence.
    return all(word in _WORDS_OF_A_DATE for word in _WORD.findall(plain)) and all(
        len(number) <= _SHORT_DAY_OR_MONTH or _YEAR.fullmatch(number)
        for number in _NUMBER.findall(plain)
    )


def _plain(text: str) -> str:
    """Lower case, with the digits of every script written as 0 to 9."""
    return "".join(
        str(unicodedata.decimal(character)) if character.isdecimal() else character
        for character in text.casefold()
    )
