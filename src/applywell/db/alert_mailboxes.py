"""The accounts that want to hear by email that applications wait for them."""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_emails import drop_account_emails, is_held
from applywell.db.accounts import require_account
from applywell.db.clock import from_now
from applywell.db.models import AccountEmailRecord, AlertMailboxRecord
from applywell.schemas.account_emails import AccountEmailClaim

_EMAIL = AccountEmailRecord
_MAILBOX = AlertMailboxRecord


async def has_alert_emails(session: AsyncSession, account_id: UUID) -> bool:
    found = await session.scalar(
        select(_MAILBOX.account_id).where(_MAILBOX.account_id == account_id)
    )
    return found is not None


async def turn_on_alert_emails(session: AsyncSession, account_id: UUID) -> None:
    await require_account(session, account_id)
    await session.execute(insert(_MAILBOX).values(account_id=account_id).on_conflict_do_nothing())


async def turn_off_alert_emails(session: AsyncSession, account_id: UUID) -> None:
    await session.execute(delete(_MAILBOX).where(_MAILBOX.account_id == account_id))
    await drop_account_emails(session, account_id, "applications_wait")


async def plan_alert_email(
    session: AsyncSession, account_id: UUID, *, after_seconds: float, spacing_seconds: float
) -> None:
    """One that already waits stands for the new questions too, unless it is being sent."""
    planned = select(
        _MAILBOX.account_id,
        literal("applications_wait"),
        func.greatest(
            from_now(after_seconds), _MAILBOX.alerted_at + timedelta(seconds=spacing_seconds)
        ),
    ).where(_MAILBOX.account_id == account_id)
    statement = insert(_EMAIL).from_select([_EMAIL.account_id, _EMAIL.kind, _EMAIL.due_at], planned)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_EMAIL.account_id, _EMAIL.kind, _EMAIL.recipient],
            set_={"due_at": statement.excluded.due_at, "attempts": 0},
            where=or_(_EMAIL.leased_until.is_not(None), _EMAIL.due_at.is_(None)),
        )
    )


async def read_last_alert_email(session: AsyncSession, account_id: UUID) -> datetime | None:
    return await session.scalar(
        select(_MAILBOX.alerted_at).where(_MAILBOX.account_id == account_id)
    )


async def record_alert_email(
    session: AsyncSession,
    claim: AccountEmailClaim,
    *,
    was_all: bool,
    spacing_seconds: float,
) -> None:
    """When that was not all there is to tell, the email goes on waiting for the rest."""
    await session.execute(
        update(_MAILBOX)
        .where(_MAILBOX.account_id == claim.account_id)
        .values(alerted_at=claim.claimed_at)
    )
    await session.execute(
        update(_EMAIL)
        .where(is_held(claim), or_(_EMAIL.due_at != claim.due_at, literal(not was_all)))
        .values(due_at=func.greatest(_EMAIL.due_at, from_now(spacing_seconds)))
    )
