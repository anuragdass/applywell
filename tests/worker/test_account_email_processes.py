from pathlib import Path
from uuid import UUID

from celery import Celery
from redis import Redis
from sqlalchemy import func, select

from applywell.db.account_emails import plan_account_email
from applywell.db.connection import Database
from applywell.db.models import AccountEmailRecord
from tests.conftest import eventually
from tests.smtp_server import HOST, MailServer, serve
from tests.worker.test_worker_processes import WORKER_ENVIRONMENT, celery_process


async def test_beat_and_a_worker_send_what_waits(
    database: Database, account_id: UUID, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    async with database.unit_of_work() as session:
        await plan_account_email(session, account_id, "confirm_address")

    async def sent() -> bool:
        async with database.unit_of_work() as session:
            return not await session.scalar(select(func.count(AccountEmailRecord.id)))

    async with serve(MailServer(), "none") as server:
        limits = WORKER_ENVIRONMENT | {
            "ACCOUNT_EMAIL_SWEEP_INTERVAL_SECONDS": "1",
            "SMTP_HOST": HOST,
            "SMTP_PORT": str(server.port),
            "SMTP_FROM": "jobs@example.com",
            "SMTP_SECURITY": "none",
            "SMTP_TIMEOUT_SECONDS": "3",
        }
        async with (
            celery_process(tmp_path / "worker.log", "worker", "--queues", "celery", **limits),
            celery_process(
                tmp_path / "beat.log", "beat", "--schedule", str(tmp_path / "schedule"), **limits
            ),
        ):
            await eventually(sent, 60)

    log = (tmp_path / "worker.log").read_text()
    [received] = server.received
    secret = received.content.decode().partition("?link=")[2].split()[0]
    assert received.recipients == ["person@example.com"]
    assert "Traceback" not in log
    assert "person@example.com" not in log
    assert secret not in log
