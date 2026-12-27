import os
import signal
from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis

from applywell.db.connection import Database
from applywell.db.models import ApplicationFormRecord
from applywell.worker.form_tasks import READ_FORM_TASK
from tests.conftest import eventually
from tests.services.test_form_reading import claim, stored_form
from tests.services.test_open_jobs import Job, add_board, add_job, decide
from tests.worker.test_skill_matching_processes import SHORT, stack

FORMS = "tests.worker.fake_forms"
LIMITS = SHORT | {"APPLICATION_FORM_SWEEP_INTERVAL_SECONDS": "1"}
# A killed reading is made again only once its lease has ended.
KILLED = LIMITS | {
    "TASK_DEADLINE_SECONDS": "3",
    "TASK_SOFT_TIME_LIMIT_SECONDS": "4",
    "TASK_TIME_LIMIT_SECONDS": "5",
    "APPLICATION_FORM_LEASE_SECONDS": "6",
}


async def want(database: Database, account_id: UUID, board: str) -> UUID:
    board_id = await add_board(database, board)
    posting_id = await add_job(database, board_id, "Gardener", Job(external_id="101"))
    await decide(database, account_id, posting_id, "apply")
    return posting_id


async def is_read(database: Database, posting_id: UUID) -> None:
    async def found() -> bool:
        return await stored_form(database, posting_id) is not None

    await eventually(found, 40)


async def test_beat_and_a_worker_read_the_form_once_someone_wants_the_job(
    database: Database, broker: Redis, celery_app: Celery, account_id: UUID, tmp_path: Path
) -> None:
    async with stack(celery_app, tmp_path, FORMS, LIMITS):
        await is_read(database, await want(database, account_id, "example-orchard"))
        broker.flushdb()
        await is_read(database, await want(database, account_id, "example-meadow"))


async def test_a_reading_whose_worker_is_killed_is_made_again_after_the_lease(
    database: Database, broker: Redis, celery_app: Celery, account_id: UUID, tmp_path: Path
) -> None:
    posting_id = await want(database, account_id, "blocking-once")

    async with stack(celery_app, tmp_path, FORMS, KILLED):

        async def reading() -> bool:
            return broker.get("form:blocking-once:pid") is not None

        await eventually(reading)
        os.kill(int(str(broker.get("form:blocking-once:pid"))), signal.SIGKILL)
        await is_read(database, posting_id)

    assert broker.get("form:blocking-once:reads") == "2"


@pytest.mark.usefixtures("broker")
async def test_a_failure_is_recorded_without_what_the_platform_said(
    database: Database, celery_app: Celery, account_id: UUID, tmp_path: Path
) -> None:
    posting_id = await want(database, account_id, "gone")

    async with stack(celery_app, tmp_path, FORMS, LIMITS) as logs:

        async def recorded() -> bool:
            async with database.unit_of_work() as session:
                record = await session.get(ApplicationFormRecord, posting_id)
            return record is not None and record.failure == "job_not_found"

        await eventually(recorded, 40)

    log = logs[0].read_text()
    assert f"Form of posting {posting_id} not read (job_not_found)" in log
    assert "private words" not in log


async def test_a_message_for_a_form_that_is_being_read_reads_nothing(
    database: Database, broker: Redis, celery_app: Celery, account_id: UUID, tmp_path: Path
) -> None:
    posting_id = await want(database, account_id, "example-orchard")
    await claim(database, posting_id)

    async with stack(celery_app, tmp_path, FORMS, LIMITS) as logs:
        celery_app.send_task(READ_FORM_TASK, args=[str(posting_id)])

        async def handled() -> bool:
            return f"{READ_FORM_TASK}[" in logs[0].read_text()

        await eventually(handled, 40)

    assert broker.get("form:example-orchard:reads") is None
