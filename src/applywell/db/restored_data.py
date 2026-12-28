"""Data from a backup does not know what was sent, ended or used after it was saved."""

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.agent_state import set_paused
from applywell.db.autopilot import turn_off
from applywell.db.connected_mailboxes import send_automatically
from applywell.db.models import (
    AccountLinkRecord,
    AccountRecord,
    AccountSessionRecord,
    SubmissionRecord,
)
from applywell.db.recruiter_emails import withdraw_approved_emails


async def secure_restored_data(session: AsyncSession) -> None:
    """Nothing is sent until a person looks again, and nobody gets in by what had ended."""
    for account_id in (await session.scalars(select(AccountRecord.id))).all():
        await set_paused(session, account_id, True)
        await turn_off(session, account_id)
        await send_automatically(session, account_id, turned_on=False)
        await withdraw_approved_emails(session, account_id)
    await session.execute(delete(SubmissionRecord).where(SubmissionRecord.state == "approved"))
    await session.execute(delete(AccountLinkRecord))
    await session.execute(delete(AccountSessionRecord))
