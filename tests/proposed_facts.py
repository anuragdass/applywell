"""Offers facts as a reading would, without a resume."""

from collections.abc import Sequence
from uuid import UUID

from applywell.db import profile_facts
from applywell.db.connection import Database
from applywell.schemas.profile import Fact, ProposedFact


async def propose_facts(
    account_id: UUID, proposals: Sequence[ProposedFact], *, database: Database
) -> tuple[Fact, ...]:
    async with database.unit_of_work() as session:
        return await profile_facts.add_proposed_facts(session, account_id, proposals)
