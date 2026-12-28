from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.models import JobBoardRecord
from applywell.schemas.job_boards import JobBoard, JobBoardAddress


async def add_job_board(session: AsyncSession, address: JobBoardAddress) -> JobBoard:
    """A board that is read like those of the starter companies."""
    record = JobBoardRecord(**address.model_dump())
    session.add(record)
    await session.flush()
    await session.refresh(record)
    return JobBoard(id=record.id, company=record.company, **address.model_dump())
