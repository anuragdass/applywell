from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.deletes import delete_backlog
from applywell.db.models import EventRecord
from applywell.schemas.events import AgentStateChanged, Event, EventKind

EVENTS_CHANNEL = "applywell_events"
HEARTBEAT_CHANNEL = "applywell_heartbeat"
EVENT_WRITE_LOCK_KEY = 0x6A6F625F6576


async def publish_event(session: AsyncSession, kind: EventKind, payload: AgentStateChanged) -> int:
    # Ids are allocated before commit; holding this lock until commit makes id order commit order.
    await session.execute(select(func.pg_advisory_xact_lock(EVENT_WRITE_LOCK_KEY)))
    record = EventRecord(kind=kind, payload=payload.model_dump(mode="json"))
    session.add(record)
    await session.flush()
    await session.execute(select(func.pg_notify(EVENTS_CHANNEL, str(record.id))))
    return record.id


async def send_heartbeat(session: AsyncSession) -> None:
    await session.execute(select(func.pg_notify(HEARTBEAT_CHANNEL, "")))


async def events_after(session: AsyncSession, last_id: int) -> list[Event]:
    records = await session.scalars(
        select(EventRecord).where(EventRecord.id > last_id).order_by(EventRecord.id)
    )
    return [Event.model_validate(record) for record in records]


async def latest_event_id(session: AsyncSession) -> int:
    return await session.scalar(select(func.coalesce(func.max(EventRecord.id), 0))) or 0


async def can_resume_after(session: AsyncSession, last_id: int) -> bool:
    result = await session.execute(select(func.min(EventRecord.id), func.max(EventRecord.id)))
    oldest, newest = result.one()
    if oldest is None:
        return bool(last_id == 0)
    return bool(oldest - 1 <= last_id <= newest)


async def prune_events(session: AsyncSession, keep: int) -> None:
    oldest_kept = (
        select(EventRecord.id)
        .order_by(EventRecord.id.desc())
        .offset(keep - 1)
        .limit(1)
        .scalar_subquery()
    )
    await session.execute(delete_backlog(EventRecord).where(EventRecord.id < oldest_kept))
