from uuid import UUID

from sqlalchemy import delete, literal, or_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.events import publish_event
from applywell.db.models import ApplicationRecord, FittedResumeRecord
from applywell.schemas.applications import ApplicationClaim
from applywell.schemas.events import ApplicationsChanged
from applywell.schemas.fitted_resumes import FittedResume

_APPLICATION = ApplicationRecord
_FITTED = FittedResumeRecord


async def find_fitted_resume(session: AsyncSession, application_id: UUID) -> FittedResume | None:
    record = await session.get(_FITTED, application_id, populate_existing=True)
    return None if record is None else FittedResume.model_validate(record)


async def write_fitted_resume(
    session: AsyncSession, application_id: UUID, fitted: FittedResume
) -> None:
    """The caller holds the application, so that no preparation writes at the same time."""
    values = fitted.model_dump(mode="json")
    await session.execute(
        insert(_FITTED)
        .values(application_id=application_id, **values)
        .on_conflict_do_update(index_elements=[_FITTED.application_id], set_=values)
    )


async def keep_made_resume(
    session: AsyncSession, claim: ApplicationClaim, fitted: FittedResume
) -> bool:
    """False, and nothing written, when a newer claim has taken over. What the person has to look
    at first is not sent by autopilot meanwhile."""
    held = await session.scalar(
        update(_APPLICATION)
        .where(
            _APPLICATION.id == claim.application_id,
            _APPLICATION.leased_until == claim.leased_until,
        )
        .values(held_back=or_(_APPLICATION.held_back, literal(fitted.state == "to_check")))
        .returning(_APPLICATION.id)
    )
    if held is None:
        return False
    await write_fitted_resume(session, claim.application_id, fitted)
    return True


async def forget_fitted_resume(
    session: AsyncSession, account_id: UUID, application_id: UUID
) -> None:
    await session.execute(delete(_FITTED).where(_FITTED.application_id == application_id))
    await publish_event(session, account_id, ApplicationsChanged())
