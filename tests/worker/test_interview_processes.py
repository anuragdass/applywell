import json
from collections.abc import Generator
from pathlib import Path

import pytest
from celery import Celery
from sqlalchemy import select

from applywell.db.connection import Database
from applywell.db.models import InterviewRecord
from applywell.schemas.applications import WantedJob
from applywell.services.applications import record_applied_by_hand
from applywell.services.interviews import prepare_for_interview
from applywell.worker.interview_tasks import PREPARE_INTERVIEW_TASK
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import eventually
from tests.graphs.test_application import board_id, job
from tests.services.requirement_fit.asking import Asks, was_read
from tests.worker.test_application_processes import ENVIRONMENT
from tests.worker.test_board_refresh_processes import logged
from tests.worker.test_resume_reading_processes import LIMITS, slow_worker
from tests.worker.test_worker_processes import celery_process

__all__ = ["board_id", "job"]

QUESTION = "How would you look after an orchard?"


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as server:
        server.tool_name = "InterviewDraft"
        drafted = {"asked_for": 1, "question": QUESTION, "facts": []}
        server.answer = json.dumps({"questions": [drafted]})
        yield server


@pytest.fixture
async def invited(database: Database, job: WantedJob) -> WantedJob:
    """A job whose interview the person wants to prepare for."""
    await was_read(database, job.posting_id, Asks("skill", ("orchards",)))
    assert await record_applied_by_hand(job, database=database)
    assert await prepare_for_interview(job, database=database)
    return job


async def stored(database: Database) -> InterviewRecord:
    async with database.unit_of_work() as session:
        return (await session.scalars(select(InterviewRecord))).one()


def send(celery_app: Celery, job: WantedJob) -> None:
    celery_app.send_task(PREPARE_INTERVIEW_TASK, args=[str(job.account_id), str(job.posting_id)])


@pytest.mark.usefixtures("invited", "broker")
async def test_beat_and_the_workers_write_the_questions_someone_asked_for(
    database: Database, celery_app: Celery, server: ModelServer, tmp_path: Path
) -> None:
    limits = LIMITS | ENVIRONMENT
    quick = ("worker", "--hostname", "sweeping@probe", "--queues", "celery")

    async def ready() -> bool:
        return (await stored(database)).state == "ready"

    async with (
        slow_worker(celery_app, tmp_path / "slow.log", server, **ENVIRONMENT),
        celery_process(tmp_path / "quick.log", *quick, **limits),
        celery_process(
            tmp_path / "beat.log", "beat", "--schedule", str(tmp_path / "schedule"), **limits
        ),
    ):
        await eventually(ready, 60)

    assert QUESTION in json.dumps((await stored(database)).questions)
    assert "Traceback" not in (tmp_path / "slow.log").read_text()


@pytest.mark.usefixtures("broker")
async def test_a_used_up_quota_is_logged_and_waited_for(
    database: Database, celery_app: Celery, server: ModelServer, invited: WantedJob, tmp_path: Path
) -> None:
    server.status = 429
    server.headers = [("retry-after", "3600")]
    log = tmp_path / "slow.log"

    async with slow_worker(celery_app, log, server, LLM_MAX_RETRIES="0", **ENVIRONMENT):
        send(celery_app, invited)
        await logged(log, "not prepared (QuotaUsedUpError")

    record = await stored(database)
    assert (record.state, record.unfinished_claims, record.leased_until) == ("asked", 0, None)


@pytest.mark.usefixtures("broker")
async def test_a_defect_is_logged_and_counts_as_an_attempt(
    database: Database, celery_app: Celery, server: ModelServer, invited: WantedJob, tmp_path: Path
) -> None:
    log = tmp_path / "slow.log"

    async with slow_worker(
        celery_app, log, server, "tests.worker.breaks_interviews", **ENVIRONMENT
    ):
        send(celery_app, invited)
        await logged(log, "not prepared, something broke")

    record = await stored(database)
    assert (record.state, record.unfinished_claims, record.leased_until) == ("asked", 1, None)
