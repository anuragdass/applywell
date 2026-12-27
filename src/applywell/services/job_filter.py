import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from itertools import chain

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.search_words import read_company_keys, read_title_words
from applywell.schemas.open_jobs import (
    EqualSpellings,
    FitRule,
    JobFilter,
    RoleTerms,
    Spelling,
    Term,
    WantedRole,
    WordSet,
)
from applywell.schemas.profile import JobPreferences, Market
from applywell.services.job_traits import accepted_traits

type _Group = tuple[WordSet, ...]


@dataclass(frozen=True, slots=True)
class _Swap:
    words: WordSet
    different_beside: frozenset[str]
    levels: frozenset[str]
    serves: WordSet


@cache
def equal_spellings() -> EqualSpellings:
    listed = files(__package__).joinpath("equal_spellings.toml")
    return EqualSpellings.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


async def job_filter_for(
    session: AsyncSession,
    markets: tuple[Market, ...],
    preferences: JobPreferences | None,
    *,
    fit: FitRule | None = None,
) -> JobFilter:
    avoided = () if preferences is None else preferences.companies_to_avoid
    keys = await read_company_keys(session, avoided) if avoided else ()
    return JobFilter(
        markets=markets,
        avoided_companies=keys,
        accepted=accepted_traits(preferences),
        fit=fit,
    )


async def wanted_roles(session: AsyncSession, roles: Sequence[str]) -> tuple[WantedRole, ...]:
    table = equal_spellings()
    either = table.usually_equal
    texts = tuple(
        chain(
            roles,
            either.words,
            either.different_jobs_beside,
            either.levels,
            *(group.spellings for group in table.group),
        )
    )
    words = iter(await read_title_words(session, texts))
    role_words = [next(words) for _ in roles]
    swap = _Swap(
        words=tuple(chain.from_iterable(next(words) for _ in either.words)),
        different_beside=frozenset(
            chain.from_iterable(next(words) for _ in either.different_jobs_beside)
        ),
        levels=frozenset(chain.from_iterable(next(words) for _ in either.levels)),
        serves=either.says_who_it_serves_before,
    )
    groups = [tuple(next(words) for _ in group.spellings) for group in table.group]
    return tuple(
        WantedRole(name=name, terms=_terms(role, groups, swap))
        for name, role in zip(roles, role_words, strict=True)
        if role
    )


def _terms(role: WordSet, groups: Sequence[_Group], swap: _Swap) -> RoleTerms:
    longest_first = sorted(
        ((words, group) for group in groups for words in group),
        key=lambda found: len(found[0]),
        reverse=True,
    )
    taken: set[int] = set()
    terms: list[Term] = []
    for words, group in longest_first:
        for start in range(len(role) - len(words) + 1):
            places = set(range(start, start + len(words)))
            if role[start : start + len(words)] == words and not places & taken:
                taken |= places
                terms.append(tuple(Spelling(words=spelled) for spelled in group))
    left = tuple(word for place, word in enumerate(role) if place not in taken)
    terms.extend(_term_of(word, role, left, swap) for word in left)
    return tuple(dict.fromkeys(terms))


def _term_of(word: str, role: WordSet, left: WordSet, swap: _Swap) -> Term:
    own = Spelling(words=(word,))
    says_more_than_a_level = bool(set(role) - swap.levels - set(swap.words))
    if word not in swap.words or swap.different_beside & set(left) or not says_more_than_a_level:
        return (own,)
    others = (other for other in swap.words if other != word)
    beside = tuple(sorted(swap.different_beside))
    return (
        own,
        *(
            Spelling(words=(other,), not_right_after=beside, not_right_before=swap.serves)
            for other in others
        ),
    )
