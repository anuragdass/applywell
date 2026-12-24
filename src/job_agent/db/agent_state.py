from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_agent.db.events import publish_event
from job_agent.db.models import AGENT_STATE_ID, AgentStateRecord
from job_agent.schemas.agent import AgentState
from job_agent.schemas.events import AgentStateChanged


async def get_agent_state(session: AsyncSession) -> AgentState:
    query = select(AgentStateRecord).where(AgentStateRecord.id == AGENT_STATE_ID)
    record = (await session.scalars(query)).one_or_none()
    if record is None:
        await session.execute(
            insert(AgentStateRecord).values(id=AGENT_STATE_ID).on_conflict_do_nothing()
        )
        record = (await session.scalars(query)).one()
    return AgentState.model_validate(record)


async def set_paused(session: AsyncSession, paused: bool) -> AgentState:
    await get_agent_state(session)
    changed = await session.scalar(
        update(AgentStateRecord)
        .where(AgentStateRecord.id == AGENT_STATE_ID, AgentStateRecord.paused != paused)
        .values(paused=paused, updated_at=func.now())
        .returning(AgentStateRecord.id)
    )
    if changed is not None:
        await publish_event(session, "agent_state_changed", AgentStateChanged(paused=paused))
    return await get_agent_state(session)
