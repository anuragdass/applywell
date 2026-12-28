from uuid import UUID

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.models import ScanPermissionRecord


async def allow_scans(session: AsyncSession, account_id: UUID, recipient: str) -> None:
    """Takes the place of a yes to another recipient."""
    await require_account(session, account_id)
    statement = insert(ScanPermissionRecord).values(account_id=account_id, recipient=recipient)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[ScanPermissionRecord.account_id],
            set_={"recipient": statement.excluded.recipient, "allowed_at": func.now()},
            where=ScanPermissionRecord.recipient != statement.excluded.recipient,
        )
    )


async def forbid_scans(session: AsyncSession, account_id: UUID) -> None:
    await require_account(session, account_id)
    await session.execute(
        delete(ScanPermissionRecord).where(ScanPermissionRecord.account_id == account_id)
    )


async def are_scans_allowed(session: AsyncSession, account_id: UUID, recipient: str) -> bool:
    allowed = exists().where(
        ScanPermissionRecord.account_id == account_id, ScanPermissionRecord.recipient == recipient
    )
    return (await session.execute(select(allowed))).scalar_one()
