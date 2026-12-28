import json
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import func, select, update

from applywell.db.connection import Database
from applywell.db.models import PostingReadingRecord
from applywell.worker.posting_tasks import READ_POSTING_TASK
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import eventually
from tests.services.test_open_jobs import Job, add_board, add_job
from tests.services.test_posting_choice import looks_for
from tests.worker.test_board_refresh_processes import logged
from tests.worker.test_resume_reading_processes import LIMITS, kill, quick_worker, slow_worker
from tests.worker.test_worker_processes import celery_process

POSTING = "Requirements\n\n- Knife skills\n\nBenefits\n\n- Staff meals"
ANSWER = {"requirements": [{"lines": [5], "kind": "skill", "any_of": [{"name": "Knife skills"}]}]}
ENVIRONMENT = {
    "POSTING_READING_LEASE_SECONDS": LIMITS["RESUME_READING_LEASE_SECONDS"],
    "POSTING_SWEEP_INTERVAL_SECONDS": "1",
}


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as server:
        server.tool_name = "PostingAnswer"
        server.answer = json.dumps(ANSWER)
        yield server


@pytest.fixture
async def posting_ids(database: Database, account_id: UUID) -> list[UUID]:
    await looks_for(database, account_id, "Line cook")
    board_id = await add_board(database, "example-kitchen", "Example Kitchen")
    return [
        await add_job(database, board_id, title, Job(description=POSTING))
        for title in ("Line cook", "Senior line cook")
    ]


@dataclass(frozen=True)
class Rig:
    database: Database
    broker: Redis
    celery_app: Celery
    server: ModelServer
    posting_id: UUID

    def send(self) -> None:
        self.celery_app.send_task(READ_POSTING_TASK, args=[str(self.posting_id)])


@pytest.fixture
def rig(
    database: Database,
    broker: Redis,
    celery_app: Celery,
    server: ModelServer,
    posting_ids: list[UUID],
) -> Rig:
    return Rig(database, broker, celery_app, server, posting_ids[0])


async def readings(database: Database) -> list[PostingReadingRecord]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(PostingReadingRecord)))


async def read_count(database: Database, expected: int) -> None:
    async def reached() -> bool:
        return sum(one.read_at is not None for one in await readings(database)) == expected

    await eventually(reached, 60)


@asynccontextmanager
async def whole_stack(
    celery_app: Celery, folder: Path, server: ModelServer
) -> AsyncGenerator[Path]:
    log = folder / "slow.log"
    beat = LIMITS | ENVIRONMENT
    ai = {"LLM_MODEL": "openai:made-up-model", "LLM_API_KEY": "a-key"}
    async with (
        slow_worker(celery_app, log, server, LLM_MAX_RETRIES="0", **ENVIRONMENT),
        celery_process(
            folder / "quick.log",
            "worker",
            "--hostname",
            "choosing@probe",
            "--queues",
            "celery",
            **LIMITS | ENVIRONMENT | ai,
        ),
        celery_process(folder / "beat.log", "beat", "--schedule", str(folder / "schedule"), **beat),
    ):
        yield log


@pytest.mark.usefixtures("posting_ids", "broker")
async def test_the_sweep_alone_gets_the_best_postings_read_once(
    database: Database, celery_app: Celery, server: ModelServer, tmp_path: Path
) -> None:
    async with whole_stack(celery_app, tmp_path, server) as log:
        await read_count(database, 2)
        await logged(tmp_path / "quick.log", "applywell.sweep_postings", 6)

    assert len(server.requests) == 2
    assert "Traceback" not in log.read_text()


@pytest.mark.usefixtures("posting_ids", "broker")
async def test_a_used_up_quota_is_asked_once_for_all_postings(
    database: Database, celery_app: Celery, server: ModelServer, tmp_path: Path
) -> None:
    server.status = 429
    server.headers = [("retry-after", "3600")]

    async with whole_stack(celery_app, tmp_path, server) as log:
        await logged(log, "not read (QuotaUsedUpError")
        await logged(tmp_path / "quick.log", "applywell.sweep_postings", 8)

    assert len(server.requests) == 1
    [held] = await readings(database)
    assert (held.waits_for_ai, held.unfinished_claims, held.failure) == (True, 0, None)


async def test_a_reading_whose_worker_is_killed_is_made_again_after_the_lease(
    rig: Rig, tmp_path: Path
) -> None:
    rig.server.delay_seconds = 60
    rig.send()
    async with slow_worker(
        rig.celery_app, tmp_path / "first.log", rig.server, **ENVIRONMENT
    ) as worker:

        async def asked() -> bool:
            return bool(rig.server.requests)

        await eventually(asked, 40)
        await kill(worker)
    [interrupted] = await readings(rig.database)
    assert (interrupted.read_at, interrupted.unfinished_claims) == (None, 1)
    rig.broker.delete("postings", "unacked", "unacked_index")
    async with rig.database.unit_of_work() as session:
        await session.execute(
            update(PostingReadingRecord).values(next_reading_at=func.now(), leased_until=None)
        )
    rig.server.delay_seconds = 0

    async with (
        quick_worker(rig.celery_app, tmp_path / "quick.log"),
        slow_worker(rig.celery_app, tmp_path / "second.log", rig.server, **ENVIRONMENT),
    ):
        rig.send()
        await read_count(rig.database, 1)

    [read] = await readings(rig.database)
    assert read.unfinished_claims == 0


async def test_a_defect_is_logged_and_counts_as_an_attempt(rig: Rig, tmp_path: Path) -> None:
    log = tmp_path / "slow.log"
    async with slow_worker(
        rig.celery_app, log, rig.server, "tests.worker.breaks_posting", **ENVIRONMENT
    ):
        rig.send()
        await logged(log, f"Posting {rig.posting_id} not read, something broke")

    [reading] = await readings(rig.database)
    assert (reading.unfinished_claims, reading.leased_until, reading.failure) == (1, None, None)
