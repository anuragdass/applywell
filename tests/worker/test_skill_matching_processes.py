import asyncio
import os
import signal
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import delete, select

from applywell.db.connection import Database
from applywell.db.models import SkillMatchRecord, SkillMatchStateRecord
from applywell.schemas.career import Skill
from applywell.services.profile import add_facts
from applywell.worker.skill_tasks import SWEEP_SKILL_MATCHES_TASK
from tests.conftest import add_account, eventually
from tests.services.test_open_jobs import add_board
from tests.services.test_skill_search import post
from tests.worker.redis_client import redis_client
from tests.worker.test_board_refresh_processes import QueuedMessage
from tests.worker.test_worker_processes import NODE, celery_process, quiet

SHORT = {
    "APPLICATION_FORM_TIMEOUT_SECONDS": "1",
    "PUSH_TIMEOUT_SECONDS": "1",
    "TASK_DEADLINE_SECONDS": "8",
    "TASK_SOFT_TIME_LIMIT_SECONDS": "9",
    "TASK_TIME_LIMIT_SECONDS": "10",
    "SKILL_MATCH_LEASE_SECONDS": "11",
    "SKILL_MATCH_SWEEP_INTERVAL_SECONDS": "1",
}
# A run that breaks is given up only once its lease has ended.
BROKEN = {
    "APPLICATION_FORM_TIMEOUT_SECONDS": "1",
    "PUSH_TIMEOUT_SECONDS": "1",
    "TASK_DEADLINE_SECONDS": "3",
    "TASK_SOFT_TIME_LIMIT_SECONDS": "4",
    "TASK_TIME_LIMIT_SECONDS": "5",
    "SKILL_MATCH_LEASE_SECONDS": "6",
    "SKILL_MATCH_SWEEP_INTERVAL_SECONDS": "1",
    "SKILL_MATCH_MAX_ATTEMPTS": "1",
}
SKILL = "Espalier pruning"


@asynccontextmanager
async def stack(
    celery_app: Celery,
    folder: Path,
    probe: str | None = None,
    limits: Mapping[str, str] = SHORT,
) -> AsyncGenerator[list[Path]]:
    logs = [folder / "worker.log", folder / "beat.log"]
    include = ("--include", probe) if probe else ()
    async with (
        celery_process(
            logs[0], "worker", *include, "--hostname", NODE, "--queues", "celery", **limits
        ),
        celery_process(logs[1], "beat", "--schedule", str(folder / "schedule"), **limits),
    ):

        async def ready() -> bool:
            return bool(await asyncio.to_thread(celery_app.control.ping, [NODE], 0.5))

        await eventually(ready)
        yield logs
        with redis_client() as client:
            await quiet(client)


@pytest.fixture
async def posting_id(database: Database) -> UUID:
    board_id = await add_board(database, "example-orchard", "Example Orchard")
    return await post(database, board_id, "Espalier pruning in our orchard.")


async def add_skill(database: Database, account_id: UUID) -> None:
    await add_facts(account_id, [Skill(name=SKILL)], since=None, database=database)


async def matched(database: Database, account_id: UUID) -> list[UUID]:
    async with database.unit_of_work() as session:
        found = await session.scalars(
            select(SkillMatchRecord.posting_id).where(SkillMatchRecord.account_id == account_id)
        )
        return list(found)


async def is_matched(database: Database, account_id: UUID, posting_id: UUID) -> None:
    async def stored() -> bool:
        return await matched(database, account_id) == [posting_id]

    await eventually(stored, 40)


def assert_no_skill_named(logs: list[Path]) -> None:
    for log in logs:
        assert "spalier" not in log.read_text()


async def test_beat_and_a_worker_match_a_skill_with_nothing_sent_by_the_web(
    database: Database, broker: Redis, celery_app: Celery, posting_id: UUID, tmp_path: Path
) -> None:
    account_id = await add_account(database)
    await add_skill(database, account_id)
    # As for an account that had its skills before matching was installed.
    async with database.unit_of_work() as session:
        await session.execute(delete(SkillMatchStateRecord))

    async with stack(celery_app, tmp_path) as logs:
        await is_matched(database, account_id, posting_id)
        broker.flushdb()
        other_id = await add_account(database, "other@example.com")
        await add_skill(database, other_id)
        await is_matched(database, other_id, posting_id)

    assert_no_skill_named(logs)


async def test_a_run_whose_worker_is_killed_is_made_again_after_the_lease(
    database: Database, broker: Redis, celery_app: Celery, posting_id: UUID, tmp_path: Path
) -> None:
    account_id = await add_account(database)
    await add_skill(database, account_id)

    async with stack(celery_app, tmp_path, "tests.worker.stalls_matching") as logs:

        async def searching() -> bool:
            return broker.get("matching:pid") is not None

        await eventually(searching)
        os.kill(int(str(broker.get("matching:pid"))), signal.SIGKILL)
        assert await matched(database, account_id) == []
        await is_matched(database, account_id, posting_id)

    async with database.unit_of_work() as session:
        stored = await session.get_one(SkillMatchStateRecord, account_id)
    assert (stored.leased_until, stored.unfinished_claims, stored.failed_at) == (None, 0, None)
    assert_no_skill_named(logs)


async def test_a_run_that_keeps_breaking_is_recorded_without_naming_the_skill(
    database: Database, broker: Redis, celery_app: Celery, posting_id: UUID, tmp_path: Path
) -> None:
    account_id = await add_account(database)
    await add_skill(database, account_id)

    async def state() -> SkillMatchStateRecord:
        async with database.unit_of_work() as session:
            return await session.get_one(SkillMatchStateRecord, account_id)

    async def given_up() -> bool:
        return (await state()).failed_at is not None

    async with stack(celery_app, tmp_path, "tests.worker.breaks_matching", BROKEN) as logs:
        await eventually(given_up, 40)

    stored = await state()
    assert (stored.next_matching_at, stored.leased_until) == (None, None)
    assert broker.get("matching:calls") == "1"
    assert "SkillMatchingBrokeError('KeyError')" in logs[0].read_text()
    assert_no_skill_named(logs)


async def test_a_sweep_queues_no_more_than_its_limit_and_each_message_expires(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    for email in ("person@example.com", "other@example.com"):
        await add_skill(database, await add_account(database, email))
    log = tmp_path / "worker.log"
    limits = {"SKILL_MATCH_SWEEP_LIMIT": "1", "SKILL_MATCH_SWEEP_INTERVAL_SECONDS": "60"}

    # The worker leaves the matching queue alone, so what the sweep sent stays there.
    async with celery_process(log, "worker", "--hostname", NODE, "--queues", "sweeps", **limits):
        celery_app.send_task(SWEEP_SKILL_MATCHES_TASK, queue="sweeps")

        async def swept() -> bool:
            waiting = broker.llen("sweeps") or broker.hlen("unacked")
            return not waiting and bool(broker.llen("celery"))

        await eventually(swept)
        assert broker.llen("celery") == 1
        message = QueuedMessage.model_validate_json(str(broker.lindex("celery", 0)))
        remaining = message.headers.expires - datetime.now(message.headers.expires.tzinfo)
        assert timedelta() < remaining <= timedelta(seconds=60)
        broker.flushdb()
