from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.config import Settings
from applywell.db.waiting_alerts import plan_alerts


async def plan_alert(session: AsyncSession, account_id: UUID, settings: Settings) -> None:
    """What it says is decided when it is sent, or nothing when nothing waits any more."""
    await plan_alerts(
        session,
        account_id,
        after_seconds=settings.alert_gather_seconds,
        spacing_seconds=settings.alert_spacing_seconds,
    )
