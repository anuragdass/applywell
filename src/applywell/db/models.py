from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Identity, String, false, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from applywell.db.base import Base

AGENT_STATE_ID = 1


class AgentStateRecord(Base):
    __tablename__ = "agent_state"
    __table_args__ = (CheckConstraint(f"id = {AGENT_STATE_ID}", name="single_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    paused: Mapped[bool] = mapped_column(server_default=false())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EventRecord(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    payload: Mapped[dict[str, bool]] = mapped_column(JSONB)
