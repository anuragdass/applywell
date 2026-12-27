"""The words that texts are compared by, read once for all of them."""

import re
import tomllib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from itertools import chain
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.search_words import read_search_words
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.requirement_fit import RequirementWords
from applywell.schemas.requirements import Requirement
from applywell.services.skill_names import holds

type WordsOf = Mapping[str, WordSet]
type Phrases = tuple[WordSet, ...]

_ENDINGS: Final = re.compile(r"(?<=[a-z]{4})(?:ing|ement|ment|er|or|ant|e)$")


@cache
def requirement_words() -> RequirementWords:
    listed = files(__package__).joinpath("requirement_words.toml")
    return RequirementWords.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


@dataclass(frozen=True, slots=True)
class PermissionWords:
    asks: Phrases
    us: Phrases
    india: Phrases
    more_than_permission: Phrases
    sponsor: Phrases
    refusing: Phrases


@dataclass(frozen=True, slots=True)
class Table:
    """`requirement_words.toml` as normalised words. Degree levels go from the lowest up."""

    degrees: tuple[Phrases, ...]
    unnamed_degree: Phrases
    around_a_field: Phrases
    around_a_certificate: Phrases
    around_a_language: Phrases
    little_of_a_language: Phrases
    general_experience: Phrases
    broad_fields: Phrases
    work_permission: PermissionWords


async def read_words(
    session: AsyncSession, asked: Iterable[Requirement], texts: Iterable[str]
) -> tuple[WordsOf, Table]:
    listed = requirement_words()
    permission = listed.work_permission
    lists = (
        *listed.degrees.lowest_first(),
        listed.around_a_field,
        listed.around_a_certificate,
        listed.around_a_language,
        listed.little_of_a_language,
        listed.general_experience,
        listed.broad_fields,
        listed.degrees.unnamed,
        permission.asks,
        permission.us,
        permission.india,
        permission.more_than_permission,
        permission.sponsor,
        permission.refusing,
    )
    named = ((one.evidence, *(it.name for it in one.any_of if it.name)) for one in asked)
    wanted = tuple(dict.fromkeys(chain(texts, *named, *lists)))
    words = dict(zip(wanted, await read_search_words(session, wanted), strict=True))

    def phrases(written: Sequence[str]) -> Phrases:
        return tuple(dict.fromkeys(words[one] for one in written))

    return words, Table(
        degrees=tuple(map(phrases, listed.degrees.lowest_first())),
        unnamed_degree=phrases(listed.degrees.unnamed),
        around_a_field=phrases(listed.around_a_field),
        around_a_certificate=phrases(listed.around_a_certificate),
        around_a_language=phrases(listed.around_a_language),
        little_of_a_language=phrases(listed.little_of_a_language),
        general_experience=phrases(listed.general_experience),
        broad_fields=phrases(listed.broad_fields),
        work_permission=PermissionWords(
            asks=phrases(permission.asks),
            us=phrases(permission.us),
            india=phrases(permission.india),
            more_than_permission=phrases(permission.more_than_permission),
            sponsor=phrases(permission.sponsor),
            refusing=phrases(permission.refusing),
        ),
    )


def holds_any(words: WordSet, phrases: Collection[WordSet]) -> bool:
    return any(phrase and holds(words, phrase) for phrase in phrases)


def without(words: WordSet, phrases: Collection[WordSet]) -> WordSet:
    """The words left when every one of the phrases is taken out, the longest first."""
    left = list(words)
    for phrase in sorted(phrases, key=len, reverse=True):
        start = 0
        while phrase and start < len(left):
            if tuple(left[start : start + len(phrase)]) == phrase:
                del left[start : start + len(phrase)]
            else:
                start += 1
    return tuple(left)


def stems(words: WordSet) -> WordSet:
    """Without the endings that part a trade from who works in it, as in nursing and nurse."""
    return tuple(map(_stem, words))


def _stem(word: str) -> str:
    while (shorter := _ENDINGS.sub("", word)) != word:
        word = shorter
    return word
