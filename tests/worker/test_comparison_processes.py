from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import select

from applywell.db.connection import Database
from applywell.db.models import PostingVerdictRecord
from applywell.schemas.career import Education
from applywell.services.profile import save_user_fact
from tests.conftest import eventually
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_open_jobs import add_board, add_job
from tests.worker.test_skill_matching_processes import SHORT, stack

LIMITS = SHORT | {"POSTING_COMPARISON_SWEEP_INTERVAL_SECONDS": "1"}


@pytest.fixture
async def seeker(database: Database, account_id: UUID) -> UUID:
    board_id = await add_board(database, "example-orchard", "Example Orchard")
    posting_id = await add_job(database, board_id, "Gardener")
    await was_read(database, posting_id, Asks("education", ("Master's degree",)))
    await studied(database, account_id, "BSc")
    return account_id


async def studied(database: Database, account_id: UUID, degree: str) -> None:
    education = Education(institution="Hillside College", degree=degree)
    await save_user_fact(account_id, education, database=database)


async def is_ruled_out(database: Database, account_id: UUID, *, expected: bool) -> None:
    async def stored() -> bool:
        async with database.unit_of_work() as session:
            found = await session.scalars(
                select(PostingVerdictRecord.ruled_out).where(
                    PostingVerdictRecord.account_id == account_id
                )
            )
            return list(found) == [expected]

    await eventually(stored, 40)


async def test_beat_and_a_worker_compare_what_was_read_and_follow_the_profile(
    database: Database, broker: Redis, celery_app: Celery, seeker: UUID, tmp_path: Path
) -> None:
    async with stack(celery_app, tmp_path, limits=LIMITS):
        await is_ruled_out(database, seeker, expected=True)
        broker.flushdb()
        await studied(database, seeker, "MSc")
        await is_ruled_out(database, seeker, expected=False)


@pytest.mark.usefixtures("broker", "seeker")
async def test_a_comparison_that_breaks_is_logged_without_the_profile(
    celery_app: Celery, tmp_path: Path
) -> None:
    async with stack(celery_app, tmp_path, "tests.worker.breaks_comparing", LIMITS) as logs:

        async def logged() -> bool:
            return "ComparisonBrokeError" in logs[0].read_text()

        await eventually(logged, 40)

    assert "Hillside" not in logs[0].read_text()
