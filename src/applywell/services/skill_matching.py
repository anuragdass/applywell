"""Which open postings name which confirmed skill of an account, kept in the database."""

from collections.abc import Sequence
from itertools import batched
from uuid import UUID

from applywell.config import Settings
from applywell.db import profile_facts, skill_matches
from applywell.db.connection import Database
from applywell.db.skill_mentions import read_skill_mentions
from applywell.schemas.career import Skill
from applywell.schemas.skills import (
    CountedSkill,
    SkillMatches,
    SkillMatchingClaim,
    SkillMentions,
    SkillSearch,
)
from applywell.services.skill_search import read_skill_searches

# One statement reads every open posting once: this many searches stay well inside its timeout.
_SEARCHES_AT_ONCE = 100


async def match_claimed_skills(
    claim: SkillMatchingClaim, *, database: Database, settings: Settings
) -> None:
    matches = await find_skill_matches(
        claim.account_id, database=database, max_searches=settings.skill_match_max_searches
    )
    try:
        async with database.unit_of_work() as session:
            await skill_matches.save_skill_matches(session, claim, matches)
    except skill_matches.SupersededMatchingError:
        return


async def find_skill_matches(
    account_id: UUID, *, database: Database, max_searches: int
) -> SkillMatches:
    async with database.unit_of_work() as session:
        facts = await profile_facts.list_confirmed_skills(session, account_id)
        names = {fact.id: fact.value.name for fact in facts if isinstance(fact.value, Skill)}
        searches = await read_skill_searches(session, tuple(names.values()))
    kept = searches[:max_searches]
    mentions = await _read_in_batches(kept, database)
    return SkillMatches(
        skills=tuple(
            CountedSkill(
                fact_ids=tuple(fact_id for fact_id, name in names.items() if name in search.names),
                open_count=open_count,
            )
            for search, open_count in zip(kept, mentions.open_counts, strict=True)
        ),
        postings=mentions.postings,
        left_out=len(searches) - len(kept),
    )


async def _read_in_batches(searches: Sequence[SkillSearch], database: Database) -> SkillMentions:
    postings: dict[UUID, frozenset[int]] = {}
    open_counts: list[int | None] = []
    for batch in batched(searches, _SEARCHES_AT_ONCE, strict=False):
        async with database.unit_of_work() as session:
            mentions = await read_skill_mentions(session, batch)
        for posting_id, places in mentions.postings.items():
            earlier = postings.get(posting_id, frozenset())
            postings[posting_id] = earlier.union(len(open_counts) + place for place in places)
        open_counts.extend(mentions.open_counts)
    return SkillMentions(postings=postings, open_counts=tuple(open_counts))


async def give_up_if_interrupted(
    claim: SkillMatchingClaim, *, database: Database, settings: Settings
) -> bool:
    if claim.attempt <= settings.skill_match_max_attempts:
        return False
    try:
        async with database.unit_of_work() as session:
            await skill_matches.record_skill_matching_failure(session, claim)
    except skill_matches.SupersededMatchingError:
        pass
    return True
