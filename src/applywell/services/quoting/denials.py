"""Whether a text states what its source denies, or denies what it states."""

from collections.abc import Sequence
from itertools import pairwise
from typing import Final

from applywell.services.quoting.number_words import number_words
from applywell.services.quoting.wording import clauses, stem, wording

_KNOWN: Final = wording()
_LINKS: Final = number_words().links


def turns_a_denial_round(text: str, source: str) -> bool:
    """Such as "with errors" for "without errors". Leaving it out altogether is fine."""
    stated, denied = _stated_and_denied(text)
    source_stated, source_denied = _stated_and_denied(source)
    return bool(stated & source_denied - source_stated or denied & source_stated - source_denied)


def _stated_and_denied(text: str) -> tuple[frozenset[str], frozenset[str]]:
    stated, denied = set[str](), set[str]()
    for clause in clauses(text):
        is_denied = _denies_all(clause)
        follows = False
        for word in clause:
            if word in _KNOWN.denies_what_follows:
                follows = True
            elif word in _LINKS:
                follows = follows and word in _KNOWN.still_denied
            elif word not in _KNOWN.denies_its_clause and not word[0].isdigit():
                (denied if is_denied or follows else stated).add(stem(word))
    return frozenset(stated), frozenset(denied)


def _denies_all(clause: Sequence[str]) -> bool:
    """A "not" before a number or "only" denies nothing else: "20 minutes, not 3 hours"."""
    return any(
        word in _KNOWN.denies_its_clause and not (word == "not" and _is_a_contrast(behind))
        for word, behind in pairwise((*clause, ""))
    )


def _is_a_contrast(word: str) -> bool:
    return word == "only" or word[:1].isdigit() or word in number_words().values
