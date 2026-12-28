"""Whether a rewording says something that its source does not.

A list of larger claims would never be complete. So every word of the new text has to be one of the
source, or listed as its equal: "Oversaw" for "Reported to" is refused because nothing allows it.
"""

import re
from collections.abc import Iterable
from typing import Final

from applywell.services.comparable_text import fold
from applywell.services.quoting.number_words import number_words
from applywell.services.quoting.wording import clauses, stem, wording

_KNOWN: Final = wording()
_NUMBERS: Final = number_words()
_CLAIM_ALL: Final = frozenset(("all", "every", "both", "only", "most"))
_ADDS_NOTHING: Final = (
    _NUMBERS.links - _CLAIM_ALL
    | _KNOWN.says_nothing
    | _KNOWN.denies_what_follows
    | _KNOWN.denies_its_clause
    | frozenset((*_NUMBERS.values, *_NUMBERS.limits, *_NUMBERS.months, *_NUMBERS.currencies))
)
_IMPROVED: Final = re.compile(
    r"\bimprov(?:e[sd]?|ing) (?:the |our |their )?(?P<what>[^,.;:()\d]+?)"
    r"(?= (?:by|from|to|for|in|at|on|of|across|with|through|during|while|and)\b|[,.;:(]| \d|\s*$)"
)
_DONE_TO: Final = re.compile(r"\b(?:was|were|been|being|got) (?P<deed>\w+) by\b")


def _stems(words: Iterable[str]) -> frozenset[str]:
    return frozenset(map(stem, words))


_EQUAL: Final = tuple(map(_stems, _KNOWN.equal))
_LESS: Final = _stems(_KNOWN.less)
_MORE: Final = _stems(_KNOWN.more)
_BETTER_WHEN_LESS: Final = _stems(_KNOWN.better_when_less)
_BETTER_WHEN_MORE: Final = _stems(_KNOWN.better_when_more)
_MEASURED_BY: Final = _stems(_KNOWN.measured_by)
_IMPROVE: Final = stem("improve")


def adds_a_claim(text: str, source: str, *, allowed: frozenset[str] = frozenset()) -> bool:
    """Whether a word of the text is neither in the source nor the equal of one there."""
    known = _stems(word for clause in clauses(source) for word in clause)
    equals = known.union(*(group for group in _EQUAL if group & known))
    if _IMPROVE in known:
        equals |= _ways_to_improve(source)
    elif _ways_to_improve(text) & known:
        equals |= {_IMPROVE}
    said = (word for clause in clauses(text) for word in clause)
    nothing_new = _ADDS_NOTHING | allowed
    new = (word for word in said if not {word, word.replace("'", "")} & nothing_new)
    return any(stem(word) not in equals and not word[0].isdigit() for word in new) or (
        _turns_the_deed_round(text, source)
    )


def _ways_to_improve(text: str) -> frozenset[str]:
    """What "improved" can be called there. Nothing where it is not known which way is better."""
    ways = [_way_of(found["what"]) for found in _IMPROVED.finditer(fold(text))]
    return frozenset().union(*ways)


def _way_of(what: str) -> frozenset[str]:
    words = [stem(word) for word in re.split(r"[\s-]+", what)]
    told = next((word for word in reversed(words) if word not in _MEASURED_BY), "")
    if told in _BETTER_WHEN_LESS:
        return _LESS
    return _MORE if told in _BETTER_WHEN_MORE else frozenset()


def _turns_the_deed_round(text: str, source: str) -> bool:
    """ "Trained 5 nurses" for "Was trained by 5 nurses", and the other way round."""
    return any(
        deed in _done_by_the_person(other) and deed not in _done_by_the_person(one)
        for one, other in ((text, source), (source, text))
        for deed in _done_to_the_person(one)
    )


def _done_to_the_person(text: str) -> frozenset[str]:
    return _stems(found["deed"] for found in _DONE_TO.finditer(fold(text)))


def _done_by_the_person(text: str) -> frozenset[str]:
    return _stems(re.findall(r"\w+", _DONE_TO.sub(" ", fold(text))))
