import json
from collections.abc import Generator
from pathlib import Path

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import select

from applywell.db.connection import Database
from applywell.db.models import ApplicationRecord
from applywell.schemas.applications import WantedJob
from applywell.worker.application_tasks import PREPARE_APPLICATION_TASK
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import eventually
from tests.graphs.test_application import (
    EMAIL,
    HOME,
    answers,
    ask_in_form,
    board_id,
    due,
    end_wait,
    job,
    stored,
)
from tests.worker.test_board_refresh_processes import logged
from tests.worker.test_resume_reading_processes import LIMITS, kill, quick_worker, slow_worker
from tests.worker.test_worker_processes import celery_process

__all__ = ["board_id", "job"]

ENVIRONMENT = {
    "APPLICATION_LEASE_SECONDS": LIMITS["RESUME_READING_LEASE_SECONDS"],
    "APPLICATION_SWEEP_INTERVAL_SECONDS": "1",
}


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as server:
        server.tool_name = "FormDraft"
        server.answer = json.dumps({"answers": []})
        yield server


async def is_settled(database: Database, state: str) -> None:
    async def reached() -> bool:
        async with database.unit_of_work() as session:
            found = (await session.scalars(select(ApplicationRecord.state))).all()
        return found == [state]

    await eventually(reached, 60)


@pytest.mark.usefixtures("job", "broker")
async def test_beat_and_the_workers_prepare_what_someone_wants(
    database: Database, celery_app: Celery, server: ModelServer, tmp_path: Path
) -> None:
    limits = LIMITS | ENVIRONMENT
    async with (
        slow_worker(celery_app, tmp_path / "slow.log", server, **ENVIRONMENT),
        celery_process(
            tmp_path / "quick.log",
            "worker",
            "--hostname",
            "sweeping@probe",
            "--queues",
            "celery",
            **limits,
        ),
        celery_process(
            tmp_path / "beat.log", "beat", "--schedule", str(tmp_path / "schedule"), **limits
        ),
    ):
        await is_settled(database, "ready")

    assert list(await answers(database)) == ["email"]
    assert "Traceback" not in (tmp_path / "slow.log").read_text()


@pytest.mark.usefixtures("job")
async def test_one_whose_worker_is_killed_is_prepared_again(
    database: Database,
    broker: Redis,
    celery_app: Celery,
    server: ModelServer,
    tmp_path: Path,
) -> None:
    [job] = await due(database)
    await ask_in_form(database, job.posting_id, EMAIL, HOME)
    message = [str(job.account_id), str(job.posting_id)]
    server.delay_seconds = 60
    celery_app.send_task(PREPARE_APPLICATION_TASK, args=message)
    async with slow_worker(celery_app, tmp_path / "first.log", server, **ENVIRONMENT) as worker:

        async def asked() -> bool:
            return bool(server.requests)

        await eventually(asked, 40)
        await kill(worker)
    interrupted = await stored(database)
    assert (interrupted.state, interrupted.unfinished_claims) == ("preparing", 1)
    broker.delete("applications", "unacked", "unacked_index")
    await end_wait(database)
    server.delay_seconds = 0

    async with (
        quick_worker(celery_app, tmp_path / "quick.log"),
        slow_worker(celery_app, tmp_path / "second.log", server, **ENVIRONMENT),
    ):
        celery_app.send_task(PREPARE_APPLICATION_TASK, args=message)
        await is_settled(database, "needs_you")

    assert (await stored(database)).unfinished_claims == 0


@pytest.mark.usefixtures("broker")
async def test_a_used_up_quota_is_logged_and_waited_for(
    database: Database, celery_app: Celery, server: ModelServer, job: WantedJob, tmp_path: Path
) -> None:
    await ask_in_form(database, job.posting_id, HOME)
    server.status = 429
    server.headers = [("retry-after", "3600")]
    log = tmp_path / "slow.log"

    async with slow_worker(celery_app, log, server, LLM_MAX_RETRIES="0", **ENVIRONMENT):
        celery_app.send_task(
            PREPARE_APPLICATION_TASK, args=[str(job.account_id), str(job.posting_id)]
        )
        await logged(log, "not prepared (QuotaUsedUpError")

    record = await stored(database)
    assert (record.state, record.unfinished_claims, record.leased_until) == ("preparing", 0, None)


@pytest.mark.usefixtures("broker")
async def test_a_defect_is_logged_and_counts_as_an_attempt(
    database: Database, celery_app: Celery, server: ModelServer, job: WantedJob, tmp_path: Path
) -> None:
    log = tmp_path / "slow.log"

    async with slow_worker(celery_app, log, server, "tests.worker.breaks_preparing", **ENVIRONMENT):
        celery_app.send_task(
            PREPARE_APPLICATION_TASK, args=[str(job.account_id), str(job.posting_id)]
        )
        await logged(log, "not prepared, something broke")

    record = await stored(database)
    assert (record.unfinished_claims, record.leased_until) == (1, None)
