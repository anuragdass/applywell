from uuid import UUID

from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.deletes import delete_backlog
from applywell.db.models import EventRecord
from applywell.schemas.events import EVENT, Event, EventPayload

EVENTS_CHANNEL = "applywell_events"
HEARTBEAT_CHANNEL = "applywell_heartbeat"
EVENT_WRITE_LOCK_KEY = 0x6A6F625F6576


async def publish_event(session: AsyncSession, account_id: UUID, payload: EventPayload) -> int:
    # Waiting for a deletion of the account under the lock below would hold up every writer.
    await require_account(session, account_id)
    # Ids are allocated before commit; holding this lock until commit makes id order commit order.
    await session.execute(select(func.pg_advisory_xact_lock(EVENT_WRITE_LOCK_KEY)))
    record = EventRecord(
        account_id=account_id, kind=payload.kind, payload=payload.model_dump(mode="json")
    )
    session.add(record)
    await session.flush()
    await session.execute(select(func.pg_notify(EVENTS_CHANNEL, str(record.id))))
    return record.id


async def send_heartbeat(session: AsyncSession) -> None:
    await session.execute(select(func.pg_notify(HEARTBEAT_CHANNEL, "")))


async def _read(session: AsyncSession, query: Select[EventRecord]) -> list[Event]:
    records = await session.scalars(query)
    return [EVENT.validate_python(record, from_attributes=True) for record in records]


async def events_of_all_accounts_after(session: AsyncSession, last_id: int) -> list[Event]:
    query = select(EventRecord).where(EventRecord.id > last_id).order_by(EventRecord.id)
    return await _read(session, query)


async def events_resuming_after(
    session: AsyncSession, account_id: UUID, last_id: int
) -> list[Event] | None:
    # One statement, so no cleanup falls in between; the oldest go first, so none later is missing.
    query = (
        select(EventRecord)
        .where(EventRecord.account_id == account_id, EventRecord.id >= last_id)
        .order_by(EventRecord.id)
    )
    events = await _read(session, query)
    if not events or events[0].id != last_id:
        return None
    return events[1:]


async def latest_event_id_of_all_accounts(session: AsyncSession) -> int:
    return await session.scalar(select(func.coalesce(func.max(EventRecord.id), 0))) or 0


async def latest_event_id(session: AsyncSession, account_id: UUID) -> int:
    query = select(func.coalesce(func.max(EventRecord.id), 0)).where(
        EventRecord.account_id == account_id
    )
    return await session.scalar(query) or 0


async def prune_events(session: AsyncSession, keep: int) -> None:
    # Held before any row, so an account deletion cannot deadlock this, and no old event is skipped.
    await session.execute(
        text(f"LOCK TABLE {EventRecord.__tablename__} IN SHARE ROW EXCLUSIVE MODE")
    )
    oldest_kept = (
        select(EventRecord.id)
        .order_by(EventRecord.id.desc())
        .offset(keep - 1)
        .limit(1)
        .scalar_subquery()
    )
    await session.execute(delete_backlog(EventRecord).where(EventRecord.id < oldest_kept))
