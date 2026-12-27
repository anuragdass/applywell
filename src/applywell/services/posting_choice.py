"""Which postings the AI reads next: the best jobs of every account, as far as the day allows."""

from datetime import date
from itertools import chain, zip_longest
from uuid import UUID

from applywell.config import Settings
from applywell.db import posting_readings
from applywell.db.accounts import AccountNotFoundError
from applywell.db.agent_state import some_running_accounts
from applywell.db.connection import Database
from applywell.db.resumes import is_a_resume_unread
from applywell.services.open_jobs import NoMarketsChosenError, read_best_jobs


async def choose_postings_to_read(
    *, today: date, database: Database, settings: Settings
) -> tuple[UUID, ...]:
    if not settings.chat_models():
        return ()
    async with database.unit_of_work() as session:
        # Somebody waits for a resume, and it is read with the same allowance of the provider.
        if await is_a_resume_unread(session) or await posting_readings.is_waiting_for_ai(session):
            return ()
        read = await posting_readings.count_readings_of_last_day(session)
        wanted = min(settings.posting_sweep_limit, settings.posting_reading_per_day - read)
        if wanted <= 0:
            return ()
        account_ids = await some_running_accounts(
            session, settings.posting_reading_accounts_at_once
        )
    lists = [
        await _best_jobs_of(account_id, today, database, settings) for account_id in account_ids
    ]
    in_turn = [posting_id for posting_id in chain(*zip_longest(*lists)) if posting_id is not None]
    async with database.unit_of_work() as session:
        return await posting_readings.unread_postings(session, in_turn, wanted)


async def _best_jobs_of(
    account_id: UUID, today: date, database: Database, settings: Settings
) -> tuple[UUID, ...]:
    try:
        return await read_best_jobs(
            account_id,
            today=today,
            limit=settings.posting_reading_jobs_per_account,
            database=database,
        )
    except AccountNotFoundError, NoMarketsChosenError:
        return ()
