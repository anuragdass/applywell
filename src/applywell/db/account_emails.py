"""Emails about an account that are still to be sent, at most one of each kind."""

from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from applywell.db.clock import from_now
from applywell.db.deletes import delete_backlog
from applywell.db.models import AccountEmailRecord, AccountRecord
from applywell.schemas.account_emails import AccountEmailClaim, AccountEmailKind

_EMAIL = AccountEmailRecord


async def plan_account_email(
    session: AsyncSession,
    account_id: UUID,
    kind: AccountEmailKind,
    recipient: str | None = None,
) -> None:
    """One that is just being sent stands for this one too. Without a recipient it goes to the
    address that the account has when it is sent."""
    statement = insert(_EMAIL).values(
        account_id=account_id, kind=kind, recipient=recipient, due_at=from_now(0)
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_EMAIL.account_id, _EMAIL.kind, _EMAIL.recipient],
            set_={"due_at": statement.excluded.due_at, "attempts": 0},
            where=_is_free(),
        )
    )


async def drop_account_emails(
    session: AsyncSession, account_id: UUID, kind: AccountEmailKind
) -> None:
    await session.execute(
        delete(_EMAIL).where(_EMAIL.account_id == account_id, _EMAIL.kind == kind)
    )


async def due_account_emails(session: AsyncSession, limit: int) -> tuple[UUID, ...]:
    due = await session.scalars(
        select(_EMAIL.id).where(_is_due()).order_by(_EMAIL.due_at).limit(limit)
    )
    return tuple(due)


async def claim_account_email(
    session: AsyncSession, email_id: UUID, lease_seconds: float
) -> AccountEmailClaim | None:
    claimed = await session.execute(
        update(_EMAIL)
        .where(_EMAIL.id == email_id, AccountRecord.id == _EMAIL.account_id, _is_due())
        .values(leased_until=from_now(lease_seconds), attempts=_EMAIL.attempts + 1)
        .returning(
            _EMAIL.id,
            _EMAIL.account_id,
            func.coalesce(_EMAIL.recipient, AccountRecord.email).label("recipient"),
            _EMAIL.kind,
            _EMAIL.due_at,
            from_now(0).label("claimed_at"),
            _EMAIL.leased_until,
            _EMAIL.attempts.label("attempt"),
        )
    )
    row = claimed.one_or_none()
    return AccountEmailClaim.model_validate(row) if row else None


async def end_email(session: AsyncSession, claim: AccountEmailClaim) -> None:
    """What was planned while it was sent keeps an email waiting for it."""
    ended = await session.scalar(
        delete(_EMAIL).where(is_held(claim), _EMAIL.due_at == claim.due_at).returning(_EMAIL.id)
    )
    if ended is None:
        await session.execute(
            update(_EMAIL).where(is_held(claim)).values(leased_until=None, attempts=0)
        )


async def end_sent_email(session: AsyncSession, claim: AccountEmailClaim) -> None:
    """Emails go out again, so those given up before no longer say that they do not."""
    await end_email(session, claim)
    given_up = select(_EMAIL.id).where(_EMAIL.due_at.is_(None)).with_for_update(skip_locked=True)
    await session.execute(delete_backlog(_EMAIL).where(_EMAIL.id.in_(given_up)))


async def put_back_email(
    session: AsyncSession, claim: AccountEmailClaim, delay_seconds: float
) -> None:
    await session.execute(
        update(_EMAIL)
        .where(is_held(claim))
        .values(due_at=from_now(delay_seconds), leased_until=None, failed_at=from_now(0))
    )


async def postpone_email(
    session: AsyncSession, claim: AccountEmailClaim, delay_seconds: float
) -> None:
    """Nothing went wrong with it, so this was no attempt."""
    await session.execute(
        update(_EMAIL)
        .where(is_held(claim))
        .values(due_at=from_now(delay_seconds), leased_until=None, attempts=_EMAIL.attempts - 1)
    )


async def give_up_email(session: AsyncSession, claim: AccountEmailClaim) -> None:
    await session.execute(
        update(_EMAIL)
        .where(is_held(claim))
        .values(due_at=None, leased_until=None, failed_at=from_now(0))
    )


async def emails_are_failing(session: AsyncSession) -> bool:
    """Whether any email could not be sent since the last one that could."""
    return bool(
        await session.scalar(
            select(select(_EMAIL.id).where(_EMAIL.failed_at.is_not(None)).exists())
        )
    )


def _is_free() -> ColumnElement[bool]:
    return or_(_EMAIL.leased_until.is_(None), _EMAIL.leased_until <= func.clock_timestamp())


def _is_due() -> ColumnElement[bool]:
    return and_(_EMAIL.due_at <= func.clock_timestamp(), _is_free())


def is_held(claim: AccountEmailClaim) -> ColumnElement[bool]:
    return and_(_EMAIL.id == claim.id, _EMAIL.leased_until == claim.leased_until)
