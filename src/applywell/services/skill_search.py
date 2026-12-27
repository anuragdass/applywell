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
from applywell.services.skill_names import Skill, Vocabulary, texts_read_in


@dataclass(slots=True)
class _Wanted:
    names: dict[str, None] = field(default_factory=dict)
    spellings: dict[WordSet, None] = field(default_factory=dict)
    clear: bool = False


@cache
def skill_spellings() -> SkillSpellings:
    listed = files(__package__).joinpath("skill_spellings.toml")
    return SkillSpellings.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))


async def read_skill_searches(
    session: AsyncSession, names: Sequence[str]
) -> tuple[SkillSearch, ...]:
    """One search for each different skill, in the order the skills were first named. A written
    name that lists several skills is among the names of each."""
    if not names:
        return ()
    vocabulary = await _read_vocabulary(session, names)
    wanted: dict[Skill, _Wanted] = {}
    for name in names:
        for meaning in vocabulary.meanings(name):
            skill = wanted.setdefault(meaning.skill, _Wanted())
            skill.names[name] = None
            skill.spellings.update(dict.fromkeys(meaning.skill))
            skill.clear = skill.clear or any(map(vocabulary.is_unmistakable, meaning.said))
    return tuple(_search(skill, vocabulary) for skill in wanted.values())


def _search(skill: _Wanted, vocabulary: Vocabulary) -> SkillSearch:
    names = tuple(skill.names)
    if skill.clear:
        spellings = tuple(filter(vocabulary.is_unmistakable, skill.spellings))
        return SkillSearch(names=names, state="searchable", spellings=spellings)
    return SkillSearch(names=names, state="unproven" if any(skill.spellings) else "unreadable")


async def _read_vocabulary(session: AsyncSession, names: Sequence[str]) -> Vocabulary:
    table = skill_spellings()
    groups = tuple(group.spellings for group in (*equal_spellings().group, *table.group))
    texts = tuple(
        dict.fromkeys(chain(chain.from_iterable(map(texts_read_in, names)), table.known, *groups))
    )
    words = dict(zip(texts, await read_search_words(session, texts), strict=True))
    group_of: dict[WordSet, Skill] = {}
    for spellings in groups:
        group = tuple(words[spelling] for spelling in spellings)
        group_of.update(dict.fromkeys(group, group))
    return Vocabulary(
        words=words, group_of=group_of, known=frozenset(words[it] for it in table.known)
    )
