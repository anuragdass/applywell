"""A skill that the person says they have, and where they used it."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db import profile_facts
from applywell.db.accounts import require_account
from applywell.db.connection import Database
from applywell.db.events import publish_event
from applywell.db.profile_facts import FactNotFoundError
from applywell.schemas.career import Job, Skill
from applywell.schemas.events import ProfileChanged
from applywell.schemas.profile import Fact
from applywell.services.fact_repeats import repeat_key, values_to_remember
from applywell.services.profile import require_room


class JobFullError(Exception):
    def __init__(self) -> None:
        super().__init__("the profile holds no more about this job")


@dataclass(frozen=True)
class SkillUse:
    job_id: UUID
    did: str = field(repr=False)


async def add_used_skill(
    account_id: UUID, skill: Skill, use: SkillUse | None, *, database: Database
) -> None:
    """Sent twice, it changes nothing the second time, as long as the job is still there."""
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        facts = await profile_facts.list_facts_including_unconfirmed(session, account_id)
        await _state_skill(session, account_id, skill, facts)
        if use is not None:
            await _add_to_job(session, account_id, use, facts)
        await publish_event(session, account_id, ProfileChanged())


async def _state_skill(
    session: AsyncSession, account_id: UUID, skill: Skill, facts: Sequence[Fact]
) -> None:
    held = [fact for fact in facts if isinstance(fact.value, Skill)]
    key = repeat_key(skill)
    known = next((fact for fact in held if repeat_key(fact.value) == key), None)
    if known is None:
        require_room(skill.kind, len(held), 1)
        await profile_facts.add_user_facts(session, account_id, [skill])
    elif known.confirmed_at is None:
        await profile_facts.confirm_fact(
            session, account_id, known.id, None, kept_of=values_to_remember
        )


async def _add_to_job(
    session: AsyncSession, account_id: UUID, use: SkillUse, facts: Sequence[Fact]
) -> None:
    job = next((fact.value for fact in facts if fact.id == use.job_id and fact.confirmed_at), None)
    if not isinstance(job, Job):
        raise FactNotFoundError
    if use.did in job.highlights:
        return
    try:
        longer = Job.model_validate(job.model_dump() | {"highlights": (*job.highlights, use.did)})
    except ValidationError:
        raise JobFullError from None
    await profile_facts.confirm_fact(
        session, account_id, use.job_id, longer, kept_of=values_to_remember
    )
