from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.accounts import require_account
from applywell.db.events import publish_event
from applywell.db.models import AccountRecord, AgentStateRecord
from applywell.schemas.agent import AgentState
from applywell.schemas.events import AgentStateChanged


async def get_agent_state(session: AsyncSession, account_id: UUID) -> AgentState:
    query = select(AgentStateRecord).where(AgentStateRecord.account_id == account_id)
    record = (await session.scalars(query)).one_or_none()
    if record is None:
        await require_account(session, account_id)
        await session.execute(
            insert(AgentStateRecord).values(account_id=account_id).on_conflict_do_nothing()
        )
        record = (await session.scalars(query)).one()
    return AgentState.model_validate(record)


async def some_running_accounts(session: AsyncSession, limit: int) -> Sequence[UUID]:
    """Drawn by lot, so that each gets its turn however many there are."""
    paused = exists().where(
        AgentStateRecord.account_id == AccountRecord.id, AgentStateRecord.paused
    )
    drawn = await session.scalars(
        select(AccountRecord.id).where(~paused).order_by(func.random()).limit(limit)
    )
    return drawn.all()


async def set_paused(session: AsyncSession, account_id: UUID, paused: bool) -> AgentState:
    # Taken before the state row, which a deletion of the account reaches second.
    await require_account(session, account_id)
    await get_agent_state(session, account_id)
    changed = await session.scalar(
        update(AgentStateRecord)
        .where(AgentStateRecord.account_id == account_id, AgentStateRecord.paused != paused)
        .values(paused=paused, updated_at=func.now())
        .returning(AgentStateRecord.account_id)
    )
    if changed is not None:
        await publish_event(session, account_id, AgentStateChanged(paused=paused))
    return await get_agent_state(session, account_id)
