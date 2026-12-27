"""Keeps for each account which of the postings the AI has read it is clearly not up to."""

from datetime import date
from uuid import UUID

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.posting_verdicts import read_postings_to_compare, save_verdicts
from applywell.db.profile_facts import list_confirmed_facts
from applywell.services.requirement_fit import find_ruled_out


async def compare_read_postings(
    account_id: UUID, *, today: date, database: Database, settings: Settings
) -> None:
    while True:
        async with database.consistent_reads() as session:
            due = await read_postings_to_compare(
                session, account_id, today, settings.posting_comparison_batch
            )
            if due is None:
                return
            confirmed = await list_confirmed_facts(session, account_id)
            ruled_out = await find_ruled_out(
                session, tuple(due.readings.values()), confirmed, today
            )
        async with database.unit_of_work() as session:
            await save_verdicts(
                session,
                account_id,
                due.profile_key,
                dict(zip(due.readings, ruled_out, strict=True)),
            )
