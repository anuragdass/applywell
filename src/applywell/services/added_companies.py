"""The companies that a person asks to be watched, beside those that everybody starts with."""

from typing import Final
from uuid import UUID

from applywell.config import Settings
from applywell.db import added_companies, profile_facts
from applywell.db.accounts import require_account, require_existing_account
from applywell.db.connection import Database
from applywell.db.job_postings import lock_job_board, stop_watching
from applywell.db.skill_matches import mark_postings_changed
from applywell.schemas.added_companies import CompanyAddition, CompanyRemoval, WatchedCompanies
from applywell.schemas.job_boards import CompanyName, JobBoardAddress
from applywell.schemas.profile import SETUP_KINDS
from applywell.services.job_board_links import job_board_address
from applywell.services.profile import chosen_markets
from applywell.services.starter_companies import starter_companies

# The boards of one person must not hold up those of the others.
ADDED_COMPANIES_MAX: Final = 100


class TooManyCompaniesError(Exception):
    def __init__(self) -> None:
        super().__init__("the account has added as many companies as it may")


async def add_company(
    account_id: UUID,
    link: str,
    company: CompanyName,
    *,
    database: Database,
    settings: Settings,
) -> CompanyAddition:
    """Has the company's jobs read by the worker. Nothing is requested here."""
    address = job_board_address(link)
    if address in _starting_addresses(settings):
        return "already_watched"
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        if await added_companies.has_added(session, account_id, address):
            return "already_added"
        held = await added_companies.count_added_companies(session, account_id)
        if held >= ADDED_COMPANIES_MAX:
            raise TooManyCompaniesError
        board_id = await added_companies.watch_board(session, address, company)
        await added_companies.add_company(session, account_id, board_id)
    return "added"


async def remove_company(
    account_id: UUID, board_id: UUID, *, database: Database, settings: Settings
) -> CompanyRemoval:
    """The board stays watched, and its jobs open, as long as anybody else asks for it."""
    async with database.unit_of_work() as session:
        await require_account(session, account_id, one_at_a_time=True)
        if not await added_companies.remove_company(session, account_id, board_id):
            return "gone"
        # Locked before looking, so that nobody can add it in between.
        board = await lock_job_board(session, board_id)
        address = JobBoardAddress.model_validate(
            {"platform": board.platform, "name": board.name, "region": board.region}
        )
        wanted = await added_companies.is_added_by_anyone(session, board_id)
        if wanted or address in _starting_addresses(settings):
            return "watched_for_others"
        if await stop_watching(session, board):
            await mark_postings_changed(session, gather_seconds=0)
    return "removed"


async def read_watched_companies(
    account_id: UUID, *, database: Database, settings: Settings
) -> WatchedCompanies:
    async with database.consistent_reads() as session:
        await require_existing_account(session, account_id)
        confirmed = await profile_facts.list_confirmed_facts(session, account_id, kinds=SETUP_KINDS)
        added = await added_companies.list_added_companies(
            session, account_id, chosen_markets(confirmed)
        )
    listed = starter_companies() if settings.starter_companies else ()
    return WatchedCompanies(
        added=added,
        from_the_start=tuple(sorted((it.company for it in listed), key=str.casefold)),
    )


def _starting_addresses(settings: Settings) -> frozenset[JobBoardAddress]:
    if not settings.starter_companies:
        return frozenset()
    return frozenset(entry.address for entry in starter_companies())
