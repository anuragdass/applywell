from pathlib import Path
from uuid import UUID, uuid4

from celery import Celery
from redis import Redis
from sqlalchemy import func, select

from applywell.db.connection import Database
from applywell.db.models import WaitingAlertRecord
from applywell.db.waiting_alerts import plan_alerts
from tests.conftest import eventually
from tests.db.test_push_subscriptions import save
from tests.push_service import Browser
from tests.worker.test_worker_processes import WORKER_ENVIRONMENT, celery_process

LIMITS = WORKER_ENVIRONMENT | {"ALERT_SWEEP_INTERVAL_SECONDS": "1"}


async def test_beat_and_a_worker_find_and_settle_what_is_due(
    database: Database, account_id: UUID, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    await save(database, account_id, Browser(), uuid4())
    async with database.unit_of_work() as session:
        await plan_alerts(session, account_id, after_seconds=0, spacing_seconds=0)

    async def settled() -> bool:
        async with database.unit_of_work() as session:
            return not await session.scalar(select(func.count(WaitingAlertRecord.subscription_id)))

    async with (
        celery_process(tmp_path / "worker.log", "worker", "--queues", "celery", **LIMITS),
        celery_process(
            tmp_path / "beat.log", "beat", "--schedule", str(tmp_path / "schedule"), **LIMITS
        ),
    ):
        await eventually(settled, 60)

    assert "Traceback" not in (tmp_path / "worker.log").read_text()
