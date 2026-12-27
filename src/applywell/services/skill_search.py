import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files
from itertools import chain

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.search_words import read_search_words
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.skills import SkillSearch, SkillSpellings
from applywell.services.job_filter import equal_spellings
from applywell.services.skill_names import Skill, Vocabulary, shapes_around, texts_read_in
from applywell.services.skill_proof import ProofRules, read_proof_rules


@dataclass(slots=True)
class _Wanted:
    names: dict[str, None] = field(default_factory=dict)
    spellings: dict[WordSet, None] = field(default_factory=dict)
    clear: bool = False


@cache
def skill_spellings() -> SkillSpellings:
    listed = files(__package__).joinpath("skill_spellings.toml")
    return SkillSpellings.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


@cache
def ordinary_words() -> frozenset[str]:
    """English words and names of people and places, as a posting's words are stored."""
    listed = files(__package__).joinpath("ordinary_words.txt")
    return frozenset(listed.read_text(encoding="utf-8").split())


async def read_skill_searches(
    session: AsyncSession, names: Sequence[str]
) -> tuple[SkillSearch, ...]:
    """One search for each different skill, in the order the skills were first named. A written
    name that lists several skills is among the names of each."""
    if not names:
        return ()
    rules = await read_proof_rules(session, skill_spellings())
    vocabulary = await _read_vocabulary(session, names, rules)
    wanted: dict[Skill, _Wanted] = {}
    for name in names:
        for meaning in vocabulary.meanings(name):
            skill = wanted.setdefault(meaning.skill, _Wanted())
            skill.names[name] = None
            skill.spellings.update(dict.fromkeys((*meaning.skill, *meaning.said)))
            skill.clear = skill.clear or any(map(vocabulary.is_unmistakable, meaning.said))
    return tuple(_search(skill, vocabulary, rules) for skill in wanted.values())


async def read_vocabulary(session: AsyncSession, names: Sequence[str]) -> Vocabulary:
    """What says which skills the names mean, for these names only."""
    return await _read_vocabulary(
        session, names, await read_proof_rules(session, skill_spellings())
    )


def _search(skill: _Wanted, vocabulary: Vocabulary, rules: ProofRules) -> SkillSearch:
    names = tuple(skill.names)
    said = tuple(vocabulary.words[name] for name in names)
    doubted = (
        spelling[0]
        for spelling in skill.spellings
        if spelling and not vocabulary.is_unmistakable(spelling)
    )
    proof = rules.proof(doubted, said)
    # A listed word is read as its table reads it, so the skill's other spellings count too.
    read_as_listed = proof is not None and any(word.listed for word in proof.words)
    spellings = (
        tuple(filter(vocabulary.is_unmistakable, skill.spellings))
        if skill.clear or read_as_listed
        else ()
    )
    if spellings or proof:
        single_words = (spelling[0] for spelling in spellings if len(spelling) == 1)
        return SkillSearch(
            names=names,
            state="searchable",
            spellings=spellings,
            proof=proof,
            at_employer=rules.proof_at_employer(single_words, said),
        )
    return SkillSearch(names=names, state="unproven" if any(skill.spellings) else "unreadable")


async def _read_vocabulary(
    session: AsyncSession, names: Sequence[str], rules: ProofRules
) -> Vocabulary:
    table = skill_spellings()
    groups = tuple(group.spellings for group in (*equal_spellings().group, *table.group))
    around = shapes_around(table.general, table.vendors)
    read_in_names = chain.from_iterable(texts_read_in(name, around) for name in names)
    listed = chain(table.known, table.ordinary, table.headings, table.titles, table.wording.joined)
    texts = tuple(dict.fromkeys(chain(read_in_names, listed, *groups)))
    words = dict(zip(texts, await read_search_words(session, texts), strict=True))
    group_of: dict[WordSet, Skill] = {}
    for spellings in groups:
        group = tuple(words[spelling] for spelling in spellings)
        group_of.update(dict.fromkeys(group, group))
    return Vocabulary(
        words=words,
        group_of=group_of,
        known=frozenset(words[it] for it in table.known),
        around=around,
        ordinary=ordinary_words()
        | frozenset(chain.from_iterable(words[it] for it in table.ordinary)),
        listed=frozenset(rules.listed),
        unprovable=rules.unprovable,
        headings=frozenset(words[it] for it in table.headings),
        titles=frozenset(words[it] for it in table.titles),
        joining=frozenset(words[it] for it in table.wording.joined),
    )
