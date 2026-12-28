from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis

from applywell.db.connection import Database
from tests.conftest import eventually
from tests.services.test_autopilot_choice import BACHELORS, board_id, chosen, read_job, seeker
from tests.worker.test_skill_matching_processes import SHORT, stack

__all__ = ["board_id", "seeker"]

LIMITS = SHORT | {"AUTOPILOT_SWEEP_INTERVAL_SECONDS": "1"}


@pytest.mark.usefixtures("seeker")
async def test_beat_and_a_worker_choose_jobs_as_they_appear(
    database: Database, broker: Redis, celery_app: Celery, board_id: UUID, tmp_path: Path
) -> None:
    first = await read_job(database, board_id, "Gardener", BACHELORS)

    async def are_chosen(expected: set[UUID]) -> None:
        async def found() -> bool:
            return await chosen(database) == expected

        await eventually(found, 40)

    async with stack(celery_app, tmp_path, limits=LIMITS):
        await are_chosen({first})
        broker.flushdb()
        second = await read_job(database, board_id, "Junior gardener", BACHELORS)
        await are_chosen({first, second})


@pytest.mark.usefixtures("broker", "seeker")
async def test_a_choice_that_breaks_is_logged_without_the_profile(
    celery_app: Celery, tmp_path: Path
) -> None:
    async with stack(celery_app, tmp_path, "tests.worker.breaks_choosing", LIMITS) as logs:

        async def logged() -> bool:
            return "ChoiceBrokeError" in logs[0].read_text()

        await eventually(logged, 40)

    assert "Hillside" not in logs[0].read_text()
