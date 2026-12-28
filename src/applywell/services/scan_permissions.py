"""Whether pictures of a person's scanned resume may go to the model that can see them."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db import resumes, scan_permissions
from applywell.db.connection import Database
from applywell.schemas.scans import ScanReading, ScanToRead
from applywell.schemas.stored_resumes import ReadAgainOutcome


class OtherRecipientError(Exception):
    """The yes was given to a recipient that the pictures would not go to now."""

    def __init__(self) -> None:
        super().__init__("pictures of a resume go to another recipient than the one allowed")


async def find_scan_reading(
    account_id: UUID, *, database: Database, settings: Settings
) -> ScanReading | None:
    """None where no model that sees pictures is set up."""
    model = settings.vision_model()
    if model is None:
        return None
    async with database.unit_of_work() as session:
        allowed = await scan_permissions.are_scans_allowed(session, account_id, model.recipient)
    return ScanReading(
        recipient=model.recipient, max_pages=settings.resume_picture_max_pages, allowed=allowed
    )


async def are_scans_allowed(session: AsyncSession, account_id: UUID, settings: Settings) -> bool:
    model = settings.vision_model()
    return model is not None and await scan_permissions.are_scans_allowed(
        session, account_id, model.recipient
    )


async def allow_scans(
    account_id: UUID, recipient: str, *, database: Database, settings: Settings
) -> None:
    """`recipient` is the one that the person was told of."""
    _require_present_recipient(recipient, settings)
    async with database.unit_of_work() as session:
        await scan_permissions.allow_scans(session, account_id, recipient)


async def forbid_scans(account_id: UUID, *, database: Database) -> None:
    async with database.unit_of_work() as session:
        await scan_permissions.forbid_scans(session, account_id)


async def allow_and_read_scan(
    account_id: UUID, asked: ScanToRead, *, database: Database, settings: Settings
) -> ReadAgainOutcome:
    _require_present_recipient(asked.recipient, settings)
    async with database.unit_of_work() as session:
        await scan_permissions.allow_scans(session, account_id, asked.recipient)
        return await resumes.read_resume_again(
            session, account_id, asked.resume_id, asked.uploaded_at, as_scan=True
        )


def _require_present_recipient(recipient: str, settings: Settings) -> None:
    model = settings.vision_model()
    if model is None or model.recipient != recipient:
        raise OtherRecipientError
