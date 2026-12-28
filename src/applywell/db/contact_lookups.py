from datetime import timedelta

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import ContactLookupRecord
from applywell.schemas.recruiter_contact import RecruiterContact

_LOOKUP = ContactLookupRecord


class ContactLookup(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True, hide_input_in_errors=True)

    contact: RecruiterContact | None = Field(repr=False)
    """None when the service knows of nobody who hires there."""


async def find_contact_lookup(
    session: AsyncSession, company_key: str, *, days: int
) -> ContactLookup | None:
    """None when it was not looked up lately."""
    found = await session.scalar(
        select(_LOOKUP).where(
            _LOOKUP.company_key == company_key,
            _LOOKUP.looked_up_at > func.now() - timedelta(days=days),
        )
    )
    return None if found is None else ContactLookup.model_validate(found)


async def keep_contact_lookup(
    session: AsyncSession, company_key: str, contact: RecruiterContact | None
) -> None:
    kept = {
        "contact": contact and contact.model_dump(mode="json"),
        "looked_up_at": func.now(),
    }
    await session.execute(
        insert(_LOOKUP)
        .values(company_key=company_key, **kept)
        .on_conflict_do_update(index_elements=[_LOOKUP.company_key], set_=kept)
    )


async def forget_old_contact_lookups(session: AsyncSession, *, days: int) -> None:
    await session.execute(
        delete(_LOOKUP).where(_LOOKUP.looked_up_at <= func.now() - timedelta(days=days))
    )
