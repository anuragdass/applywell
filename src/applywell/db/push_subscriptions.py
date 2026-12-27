from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.account_sessions import hold_live_session
from applywell.db.accounts import require_account
from applywell.db.clock import from_now
from applywell.db.models import PushKeyRecord, PushSubscriptionRecord
from applywell.schemas.accounts import AccountSession
from applywell.schemas.push import PushSubscription

_ONLY_KEY = 1


class StoredSubscription(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    subscription: PushSubscription
    server_key: str


def _columns(kept: StoredSubscription) -> dict[str, str]:
    return {**kept.subscription.model_dump(), "server_key": kept.server_key}


async def save_subscription(
    session: AsyncSession,
    signed_in: AccountSession,
    subscription_id: UUID,
    kept: StoredSubscription,
    *,
    limit: int,
) -> bool:
    """False, and nothing kept, when the session has ended.

    `subscription_id` names the browser: what it was known by, whoever's it was, is replaced.
    """
    account_id = signed_in.account_id
    await require_account(session, account_id, one_at_a_time=True)
    if not await hold_live_session(session, signed_in):
        return False
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.id == subscription_id,
            PushSubscriptionRecord.endpoint != kept.subscription.endpoint,
        )
    )
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.account_id == account_id,
            PushSubscriptionRecord.server_key != kept.server_key,
        )
    )
    values = {
        "id": subscription_id,
        "account_id": account_id,
        **_columns(kept),
        "created_at": from_now(0),
    }
    statement = insert(PushSubscriptionRecord).values(values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[PushSubscriptionRecord.endpoint],
            set_={name: statement.excluded[name] for name in values},
        )
    )
    newest = (
        select(PushSubscriptionRecord.id)
        .where(PushSubscriptionRecord.account_id == account_id)
        .order_by(PushSubscriptionRecord.created_at.desc())
        .limit(limit)
    )
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.account_id == account_id,
            PushSubscriptionRecord.id.not_in(newest),
        )
    )
    return True


async def renew_subscription(
    session: AsyncSession,
    account_id: UUID,
    subscription_id: UUID,
    kept: StoredSubscription,
) -> None:
    """Changes what the account already has; it never adds a subscription."""
    found = await find_subscription(session, account_id, subscription_id)
    if found is None or found == kept:
        return
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.endpoint == kept.subscription.endpoint,
            PushSubscriptionRecord.id != subscription_id,
        )
    )
    await session.execute(
        update(PushSubscriptionRecord)
        .where(PushSubscriptionRecord.id == subscription_id)
        .values(**_columns(kept))
    )


async def find_subscription(
    session: AsyncSession, account_id: UUID, subscription_id: UUID
) -> StoredSubscription | None:
    record = await session.scalar(
        select(PushSubscriptionRecord).where(
            PushSubscriptionRecord.id == subscription_id,
            PushSubscriptionRecord.account_id == account_id,
        )
    )
    if record is None:
        return None
    return StoredSubscription(
        subscription=PushSubscription(
            endpoint=record.endpoint, p256dh=record.p256dh, auth=record.auth
        ),
        server_key=record.server_key,
    )


async def delete_subscription(session: AsyncSession, subscription_id: UUID) -> None:
    await session.execute(
        delete(PushSubscriptionRecord).where(PushSubscriptionRecord.id == subscription_id)
    )


async def delete_account_subscriptions(
    session: AsyncSession, account_id: UUID, *, keep: UUID | None
) -> None:
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.account_id == account_id,
            PushSubscriptionRecord.id.is_distinct_from(keep),
        )
    )


async def delete_settled_subscription(
    session: AsyncSession, subscription_id: UUID, age_seconds: float
) -> bool:
    """Deletes it only when it is at least this old."""
    deleted = await session.scalar(
        delete(PushSubscriptionRecord)
        .where(
            PushSubscriptionRecord.id == subscription_id,
            PushSubscriptionRecord.created_at <= from_now(-age_seconds),
        )
        .returning(PushSubscriptionRecord.id)
    )
    return deleted is not None


async def delete_subscription_of_others(
    session: AsyncSession, subscription_id: UUID, account_id: UUID
) -> None:
    await session.execute(
        delete(PushSubscriptionRecord).where(
            PushSubscriptionRecord.id == subscription_id,
            PushSubscriptionRecord.account_id != account_id,
        )
    )


async def stored_private_key(session: AsyncSession) -> str | None:
    return await session.scalar(select(PushKeyRecord.private_key))


async def keep_private_key(session: AsyncSession, private_key: str) -> str:
    """The key that is kept, which is another one when another process was first."""
    await session.execute(
        insert(PushKeyRecord)
        .values(id=_ONLY_KEY, private_key=private_key)
        .on_conflict_do_nothing(index_elements=[PushKeyRecord.id])
    )
    return (await session.execute(select(PushKeyRecord.private_key))).scalar_one()
