"""Finds whom to write to about a job: in its post, or else through a lookup service."""

import logging

import httpx2

from applywell.clients.hunter import HunterClient, LookupRefusedError
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.contact_lookups import find_contact_lookup, keep_contact_lookup
from applywell.schemas.recruiter_contact import RecruiterContact
from applywell.schemas.recruiter_emails import EmailBasis
from applywell.services.listed_contacts import choose_listed_contact, company_words
from applywell.services.post_contacts import find_contact_in_post

logger = logging.getLogger(__name__)


async def find_contact(
    basis: EmailBasis, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> RecruiterContact | None:
    contact = await find_contact_in_post(basis.title, basis.description, settings=settings)
    if contact is not None or basis.company is None:
        return contact
    return await _look_up(basis.company, database=database, http=http, settings=settings)


async def _look_up(
    company: str, *, database: Database, http: httpx2.AsyncClient, settings: Settings
) -> RecruiterContact | None:
    key = " ".join(company_words(company))
    if settings.contact_lookup_api_key is None or not key:
        return None
    async with database.unit_of_work() as session:
        known = await find_contact_lookup(session, key, days=settings.contact_lookup_days)
    if known is not None:
        return known.contact
    client = HunterClient(
        http,
        settings.contact_lookup_api_key,
        timeout_seconds=settings.contact_lookup_timeout_seconds,
    )
    try:
        listed = await client.find_hiring_addresses(company)
    except LookupRefusedError as error:
        logger.warning("No address looked up: %s", error)
        return None
    contact = choose_listed_contact(company, listed)
    async with database.unit_of_work() as session:
        await keep_contact_lookup(session, key, contact)
    return contact
