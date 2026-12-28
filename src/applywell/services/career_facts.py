"""What a person looks through to check what was read of their work and study."""

from collections import Counter
from collections.abc import Collection, Sequence
from typing import Final
from uuid import UUID

from applywell.db import profile_facts, resumes
from applywell.db.accounts import require_existing_account
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.schemas.career import (
    Achievement,
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.career_facts import CareerCounts, CareerFacts, UnusedText
from applywell.schemas.events import ProfileChanged
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import FactPart
from applywell.schemas.stored_resumes import LeftOutOfReading

# Far beyond what the longest resume that is read can list.
CONFIRMED_AT_ONCE_MAX: Final = 2000


class TooManyFactsError(Exception):
    def __init__(self) -> None:
        super().__init__("too many facts were named to confirm at once")


async def read_career_facts(account_id: UUID, *, database: Database) -> CareerFacts:
    async with database.consistent_reads() as session:
        await require_existing_account(session, account_id)
        facts = await profile_facts.list_facts_including_unconfirmed(session, account_id)
        resume = await resumes.find_resume_summary(session, account_id)
        left_out = await resumes.load_left_out(session, account_id)
    unkept = Counter(drop.part for drop in left_out.dropped) if left_out else Counter[FactPart]()
    return CareerFacts(
        jobs=_of(facts, Job),
        education=_of(facts, Education),
        skills=_of(facts, Skill),
        certifications=_of(facts, Certification),
        languages=_of(facts, Language),
        achievements=_of(facts, Achievement),
        links=_of(facts, Link),
        resume=resume,
        unkept={part: unkept[part] for part in FactPart if unkept[part]},
        unused=_unused_text(left_out) if left_out else (),
        from_pictures=left_out is not None and left_out.from_pictures,
    )


async def count_facts(account_id: UUID, *, database: Database) -> CareerCounts:
    """What a link to the facts of work and study needs, without reading any of them."""
    async with database.unit_of_work() as session:
        await require_existing_account(session, account_id)
        return await profile_facts.count_career_facts(session, account_id)


async def confirm_certain_facts(
    account_id: UUID, fact_ids: Collection[UUID], *, database: Database
) -> int:
    """Confirms all of the named facts or, if one is gone or has a doubt, none.

    Answers with how many of them were waiting.
    """
    if len(fact_ids) > CONFIRMED_AT_ONCE_MAX:
        raise TooManyFactsError
    async with database.unit_of_work() as session:
        confirmed = await profile_facts.confirm_certain_facts(session, account_id, fact_ids)
        if confirmed:
            await publish_event(session, account_id, ProfileChanged())
    return confirmed


def _of(facts: Sequence[Fact], kind: type[CareerValue]) -> tuple[Fact, ...]:
    return tuple(fact for fact in facts if isinstance(fact.value, kind))


def _unused_text(left_out: LeftOutOfReading) -> tuple[UnusedText, ...]:
    lines = [" ".join(line.split()) for line in left_out.text.split("\n")]
    return tuple(
        UnusedText(
            heading=lines[part.heading - 1] if part.heading else None,
            lines=tuple(lines[number - 1] for number in part.numbers),
        )
        for part in left_out.unused_lines
    )
