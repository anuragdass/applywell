"""Alerts that wait to be sent, at most one for each browser that has them turned on."""

from datetime import timedelta
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from applywell.db.clock import from_now
from applywell.db.models import PushSubscriptionRecord, WaitingAlertRecord

_ALERT = WaitingAlertRecord


class AlertClaim(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)

    subscription_id: UUID
    account_id: UUID
    due_at: AwareDatetime
    claimed_at: AwareDatetime
    alerted_at: AwareDatetime | None
    leased_until: AwareDatetime
    attempt: int = Field(ge=1)


async def plan_alerts(
    session: AsyncSession, account_id: UUID, *, after_seconds: float, spacing_seconds: float
) -> None:
    """One that already waits stands for the new questions too, unless it is being sent."""
    planned = select(
        PushSubscriptionRecord.id,
        func.greatest(
            from_now(after_seconds),
            PushSubscriptionRecord.alerted_at + timedelta(seconds=spacing_seconds),
        ),
    ).where(PushSubscriptionRecord.account_id == account_id)
    statement = insert(_ALERT).from_select([_ALERT.subscription_id, _ALERT.due_at], planned)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[_ALERT.subscription_id],
            set_={"due_at": statement.excluded.due_at},
            where=_ALERT.leased_until.is_not(None),
        )
    )


async def due_alerts(session: AsyncSession, limit: int) -> tuple[UUID, ...]:
    due = await session.scalars(
        select(_ALERT.subscription_id).where(_is_due()).order_by(_ALERT.due_at).limit(limit)
    )
    return tuple(due)


async def claim_alert(
    session: AsyncSession, subscription_id: UUID, lease_seconds: float
) -> AlertClaim | None:
    claimed = await session.execute(
        update(_ALERT)
        .where(
            _ALERT.subscription_id == subscription_id,
            PushSubscriptionRecord.id == _ALERT.subscription_id,
            _is_due(),
        )
        .values(
            leased_until=from_now(lease_seconds), unfinished_claims=_ALERT.unfinished_claims + 1
        )
        .returning(
            _ALERT.subscription_id,
            PushSubscriptionRecord.account_id,
            _ALERT.due_at,
            from_now(0).label("claimed_at"),
            PushSubscriptionRecord.alerted_at,
            _ALERT.leased_until,
            _ALERT.unfinished_claims.label("attempt"),
        )
    )
    row = claimed.one_or_none()
    return AlertClaim.model_validate(row) if row else None


async def end_alert(session: AsyncSession, claim: AlertClaim) -> None:
    """Questions that came up while it was sent keep an alert waiting for them."""
    ended = await session.scalar(
        delete(_ALERT)
        .where(_is_held(claim), _ALERT.due_at == claim.due_at)
        .returning(_ALERT.subscription_id)
    )
    if ended is None:
        await session.execute(
            update(_ALERT).where(_is_held(claim)).values(leased_until=None, unfinished_claims=0)
        )


async def end_sent_alert(
    session: AsyncSession,
    claim: AlertClaim,
    *,
    was_all: bool,
    spacing_seconds: float,
) -> None:
    """When that was not all there is to tell, the alert goes on waiting for the rest."""
    await session.execute(
        update(PushSubscriptionRecord)
        .where(PushSubscriptionRecord.id == claim.subscription_id)
        .values(alerted_at=claim.claimed_at)
    )
    await session.execute(
        update(_ALERT)
        .where(_is_held(claim), or_(_ALERT.due_at != claim.due_at, literal(not was_all)))
        .values(due_at=func.greatest(_ALERT.due_at, from_now(spacing_seconds)))
    )
    await end_alert(session, claim)


async def put_back_alert(
    session: AsyncSession, claim: AlertClaim, delay_seconds: float, *, counts: bool = True
) -> None:
    """Not counted when nothing went wrong with it."""
    finished = 0 if counts else 1
    await session.execute(
        update(_ALERT)
        .where(_is_held(claim))
        .values(
            due_at=from_now(delay_seconds),
            leased_until=None,
            unfinished_claims=_ALERT.unfinished_claims - finished,
        )
    )


def _is_due() -> ColumnElement[bool]:
    return and_(
        _ALERT.due_at <= func.clock_timestamp(),
        or_(_ALERT.leased_until.is_(None), _ALERT.leased_until <= func.clock_timestamp()),
    )


def _is_held(claim: AlertClaim) -> ColumnElement[bool]:
    return and_(
        _ALERT.subscription_id == claim.subscription_id, _ALERT.leased_until == claim.leased_until
    )
