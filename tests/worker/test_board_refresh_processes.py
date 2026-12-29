import asyncio
import os
import signal
import socket
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from pydantic import AwareDatetime, BaseModel
from redis import Redis
from sqlalchemy import func, select, text

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.schemas.job_boards import JobBoardAddress
from applywell.services.starter_companies import starter_companies
from applywell.worker.tasks import HEARTBEAT_TASK, REFRESH_BOARD_TASK, SWEEP_BOARDS_TASK
from tests.conftest import eventually
from tests.services.test_job_boards import add, open_ids, stored_board
from tests.tcp_link import TcpLink
from tests.worker.redis_client import redis_client
from tests.worker.test_worker_processes import (
    NODE,
    celery_process,
    quiet,
    run_health_probe,
)

BOARD_NODE = "boards@probe"
SHORT_LIMITS = {
    "FEED_TIMEOUT_SECONDS": "3",
    "WORKDAY_DETAILS_SECONDS": "0",
    "SLOW_TASK_DEADLINE_SECONDS": "4",
    "SLOW_TASK_SOFT_TIME_LIMIT_SECONDS": "5",
    "SLOW_TASK_TIME_LIMIT_SECONDS": "20",
    "BOARD_REFRESH_LEASE_SECONDS": "21",
}
PATIENT_LIMITS = {
    "FEED_TIMEOUT_SECONDS": "15",
    "WORKDAY_DETAILS_SECONDS": "0",
    "SLOW_TASK_DEADLINE_SECONDS": "16",
    "SLOW_TASK_SOFT_TIME_LIMIT_SECONDS": "17",
    "SLOW_TASK_TIME_LIMIT_SECONDS": "18",
    "BOARD_REFRESH_LEASE_SECONDS": "19",
}
# A killed read is made again only once its lease has ended, so these keep the lease short.
KILLED_READ_LIMITS = {
    "FEED_TIMEOUT_SECONDS": "6",
    "WORKDAY_DETAILS_SECONDS": "0",
    "SLOW_TASK_DEADLINE_SECONDS": "7",
    "SLOW_TASK_SOFT_TIME_LIMIT_SECONDS": "8",
    "SLOW_TASK_TIME_LIMIT_SECONDS": "9",
    "BOARD_REFRESH_LEASE_SECONDS": "10",
}


class MessageHeaders(BaseModel):
    expires: AwareDatetime


class QueuedMessage(BaseModel):
    headers: MessageHeaders


@asynccontextmanager
async def worker(
    celery_app: Celery,
    log: Path,
    node: str,
    queue: str,
    probe: str | None = None,
    **environment: str,
) -> AsyncGenerator[None]:
    modules = ("tests.worker.fake_feeds", probe)
    async with celery_process(
        log,
        "worker",
        "--include",
        ",".join(module for module in modules if module),
        "--hostname",
        node,
        "--queues",
        queue,
        "--concurrency",
        "1",
        **SHORT_LIMITS | environment,
    ):

        async def ready() -> bool:
            name = node.replace("%h", socket.gethostname())
            return bool(await asyncio.to_thread(celery_app.control.ping, [name], 0.5))

        await eventually(ready)
        yield
        # A worker stopped before it has settled its tasks can hang in its soft shutdown.
        with redis_client() as client:
            await quiet(client)


async def add_named(database: Database, name: str) -> UUID:
    return await add(database, JobBoardAddress(platform="greenhouse", name=name))


def occurrences(log: Path, line: str) -> int:
    return log.read_text().count(line)


async def logged(log: Path, line: str, times: int = 1) -> None:
    async def written() -> bool:
        return occurrences(log, line) >= times

    await eventually(written, 60)


def reads(broker: Redis, board: str) -> int:
    return int(str(broker.get(f"feed:{board}:reads") or 0))


async def test_two_deliveries_of_one_refresh_read_the_board_once(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "orchard")
    for _ in range(2):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
    assert (broker.llen("boards"), broker.llen("celery")) == (2, 0)
    log = tmp_path / "boards.log"

    async with worker(celery_app, log, BOARD_NODE, "boards"):
        await logged(log, "succeeded in", 2)

    assert reads(broker, "orchard") == 1
    assert await open_ids(database) == {"1"}
    assert log.read_text().count("succeeded in") == 2


async def test_queued_refreshes_that_are_lost_are_sent_again(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    await add_named(database, "orchard")

    async with worker(celery_app, tmp_path / "quick.log", NODE, "celery"):
        for _ in range(2):
            celery_app.send_task(SWEEP_BOARDS_TASK)

            async def queued() -> bool:
                return broker.llen("boards") == 1

            await eventually(queued)
            message = QueuedMessage.model_validate_json(str(broker.lindex("boards", 0)))
            remaining = message.headers.expires - datetime.now(message.headers.expires.tzinfo)
            assert timedelta() < remaining <= timedelta(seconds=60)
            broker.flushdb()
        celery_app.send_task(SWEEP_BOARDS_TASK)
        async with worker(celery_app, tmp_path / "boards.log", BOARD_NODE, "boards"):

            async def saved() -> bool:
                return await open_ids(database) == {"1"}

            await eventually(saved)


async def test_slow_reads_do_not_hold_up_quick_tasks(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "slow")

    async with (
        worker(celery_app, tmp_path / "quick.log", NODE, "celery"),
        worker(celery_app, tmp_path / "boards.log", BOARD_NODE, "boards", **PATIENT_LIMITS),
    ):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])

        async def reading() -> bool:
            return reads(broker, "slow") == 1

        await eventually(reading)
        celery_app.send_task(HEARTBEAT_TASK)

        async def beaten() -> bool:
            return bool((tmp_path / "quick.log").read_text().count("succeeded in"))

        await eventually(beaten, 8)
        assert "succeeded in" not in (tmp_path / "boards.log").read_text()
        await logged(tmp_path / "boards.log", "succeeded in")


async def test_an_expected_failure_is_one_warning_without_the_answer(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "gone")
    log = tmp_path / "boards.log"

    async with worker(celery_app, log, BOARD_NODE, "boards"):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
        await logged(log, "succeeded in")

    output = log.read_text()
    warning = f"WARNING applywell.worker.tasks Job board {board_id} not read (board_not_found)"
    assert output.count(warning) == 1
    assert "Traceback" not in output
    assert "private words" not in output
    assert (await stored_board(database, board_id)).last_failure == "board_not_found"


@pytest.mark.parametrize("starters", ["false", "true"])
async def test_a_sweep_that_cannot_reach_the_database_logs_one_warning(
    broker: Redis, celery_app: Celery, tmp_path: Path, starters: str
) -> None:
    log = tmp_path / "quick.log"

    async with worker(
        celery_app, log, NODE, "celery", POSTGRES_PORT="1", STARTER_COMPANIES=starters
    ):
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "raised expected: OperationalError")

    output = log.read_text()
    warning = "WARNING applywell.worker.tasks Due job boards not read, the database is unreachable"
    assert output.count(f"{warning} (OperationalError)") == 1
    assert "Starter companies" not in output
    assert "Traceback" not in output
    assert not broker.llen("boards")


async def test_due_boards_are_queued_when_a_starter_company_cannot_be_named(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    unnamed = await add(database, starter_companies()[0].address)
    await add_named(database, "orchard")
    log = tmp_path / "quick.log"

    async with worker(
        celery_app,
        log,
        NODE,
        "celery",
        STARTER_COMPANIES="true",
        DB_STATEMENT_TIMEOUT_SECONDS="1",
    ):
        async with database.unit_of_work() as session:
            await session.execute(
                select(JobBoardRecord.id)
                .where(JobBoardRecord.id == unnamed)
                .with_for_update(key_share=True)
            )
            celery_app.send_task(SWEEP_BOARDS_TASK)
            await logged(log, "raised expected: OperationalError")
        assert broker.llen("boards") == 2
        broker.delete("boards")

    output = log.read_text()
    warning = "Starter companies not stored, the database did not complete the work"
    assert output.count(f"{warning} (OperationalError)") == 1
    assert "Due job boards not read" not in output
    assert "Traceback" not in output


async def test_a_read_past_its_deadline_is_recorded_and_stays_loud(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "orchard")
    log = tmp_path / "boards.log"

    async with worker(celery_app, log, BOARD_NODE, "boards"), database.unit_of_work() as session:
        await session.execute(text("LOCK TABLE job_postings IN ACCESS EXCLUSIVE MODE"))
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
        await logged(log, "raised unexpected: TimeoutError")

    assert (await stored_board(database, board_id)).last_failure == "read_timed_out"


async def test_a_read_that_blocks_past_the_soft_limit_is_recorded(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "blocking")
    log = tmp_path / "boards.log"

    async with worker(celery_app, log, BOARD_NODE, "boards"):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
        await logged(log, "raised unexpected: SoftTimeLimitExceeded")

    assert (await stored_board(database, board_id)).last_failure == "read_timed_out"


async def test_a_read_that_was_killed_is_made_again_after_the_lease(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "stalls-once")
    async with (
        worker(celery_app, tmp_path / "quick.log", NODE, "celery"),
        worker(celery_app, tmp_path / "boards.log", BOARD_NODE, "boards", **KILLED_READ_LIMITS),
    ):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])

        async def reading() -> bool:
            return reads(broker, "stalls-once") == 1

        await eventually(reading)
        leased_until = (await stored_board(database, board_id)).next_refresh_at
        os.kill(int(str(broker.get("feed:stalls-once:pid"))), signal.SIGKILL)
        await logged(tmp_path / "boards.log", "succeeded in")
        assert reads(broker, "stalls-once") == 1

        async def read_again() -> bool:
            celery_app.send_task(SWEEP_BOARDS_TASK)
            await asyncio.sleep(0.5)
            return await open_ids(database) == {"1"}

        await eventually(read_again, 45)

    board = await stored_board(database, board_id)
    assert board.last_succeeded_at is not None
    assert board.last_succeeded_at >= leased_until
    assert (board.unfinished_claims, board.last_failure) == (0, None)
    assert reads(broker, "stalls-once") == 2


async def test_each_worker_is_healthy_only_while_it_answers_itself(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    async with worker(celery_app, tmp_path / "boards.log", "boards@%h", "boards"):

        async def answering() -> bool:
            return await run_health_probe("boards") == (0, "[]")

        await eventually(answering)
        assert await run_health_probe("celery") == (1, "[]")


async def test_a_read_that_is_killed_every_time_is_recorded_and_left_alone(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "stalls-always")
    log = tmp_path / "boards.log"

    async with (
        worker(celery_app, tmp_path / "quick.log", NODE, "celery"),
        worker(celery_app, log, BOARD_NODE, "boards", **KILLED_READ_LIMITS),
    ):

        async def swept_until(condition: Callable[[], bool]) -> None:
            async def met() -> bool:
                celery_app.send_task(SWEEP_BOARDS_TASK)
                await asyncio.sleep(0.5)
                return condition()

            await eventually(met, 45)

        async def read_started(count: int) -> None:
            await swept_until(lambda: reads(broker, "stalls-always") == count)

        for count in (1, 2):
            await read_started(count)
            os.kill(int(str(broker.get("feed:stalls-always:pid"))), signal.SIGKILL)

        warning = f"Job board {board_id} not read (read_interrupted)"
        await swept_until(lambda: occurrences(log, warning) == 1)

    board = await stored_board(database, board_id)
    assert (board.unfinished_claims, board.last_failure) == (0, "read_interrupted")
    assert board.last_checked_at is not None
    assert board.next_refresh_at - board.last_checked_at > timedelta(hours=3)
    assert reads(broker, "stalls-always") == 2


async def test_a_full_slow_queue_is_not_added_to_until_the_worker_returns(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    for number in range(3):
        await add_named(database, f"orchard-{number}")
    log = tmp_path / "quick.log"
    held_back = "Due job boards not queued"

    async with worker(celery_app, log, NODE, "celery", BOARD_SWEEP_LIMIT="2"):
        for _ in range(6):
            celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "sweep_boards", 12)
        assert broker.llen("boards") == 2
        assert occurrences(log, held_back) == 5

        async with worker(celery_app, tmp_path / "boards.log", BOARD_NODE, "boards"):

            async def all_read() -> bool:
                celery_app.send_task(SWEEP_BOARDS_TASK)
                await asyncio.sleep(0.5)
                return all(reads(broker, f"orchard-{number}") == 1 for number in range(3))

            await eventually(all_read, 30)


def assert_one_plain_warning(log: Path, board_id: UUID) -> None:
    output = log.read_text()
    warning = (
        f"Job board {board_id} not refreshed, "
        "the database did not complete the work (OperationalError)"
    )
    assert output.count(warning) == 1
    assert "Traceback" not in output
    assert "raised unexpected" not in output


async def test_a_refresh_that_cannot_claim_for_want_of_a_database_logs_one_warning(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    board_id = await add_named(database, "orchard")
    log = tmp_path / "boards.log"

    async with worker(celery_app, log, BOARD_NODE, "boards", POSTGRES_PORT="1"):
        celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
        await logged(log, "raised expected: OperationalError")

    assert_one_plain_warning(log, board_id)
    assert reads(broker, "orchard") == 0


async def test_a_database_lost_during_a_read_logs_one_warning(
    database: Database,
    settings: Settings,
    broker: Redis,
    celery_app: Celery,
    tmp_path: Path,
) -> None:
    board_id = await add_named(database, "slow")
    log = tmp_path / "boards.log"

    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        through_the_link = PATIENT_LIMITS | {
            "POSTGRES_HOST": "127.0.0.1",
            "POSTGRES_PORT": str(link.port),
        }
        async with worker(celery_app, log, BOARD_NODE, "boards", **through_the_link):
            celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])

            async def reading() -> bool:
                return reads(broker, "slow") == 1

            await eventually(reading)
            link.cut()
            await logged(log, "raised expected: OperationalError")

    assert_one_plain_warning(log, board_id)
    board = await stored_board(database, board_id)
    assert (board.unfinished_claims, board.last_succeeded_at) == (1, None)


async def test_a_sweep_that_cannot_read_the_queue_length_sends_nothing(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    await add_named(database, "orchard")
    log = tmp_path / "quick.log"

    async with worker(celery_app, log, NODE, "celery", probe="tests.worker.failing_queue_length"):
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "ConnectionError: the queue length cannot be read")
        assert broker.llen("boards") == 0

        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "succeeded in")
        assert broker.llen("boards") == 1
        broker.delete("boards")


async def test_the_sweep_holds_no_transaction_while_it_sends(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    for number in range(2):
        await add_named(database, f"orchard-{number}")
    log = tmp_path / "quick.log"

    async with worker(celery_app, log, NODE, "celery", probe="tests.worker.watched_sends"):
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "succeeded in")
        assert broker.lrange("sends:open-transactions", 0, -1) == ["0", "0"]
        broker.delete("boards")


async def stored_and_read(database: Database) -> tuple[int, int]:
    async with database.unit_of_work() as session:
        counts = await session.execute(
            select(func.count(), func.count(JobBoardRecord.last_checked_at))
        )
        stored, read = counts.one()
    return stored, read


async def job_count(database: Database, company: str) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            select(func.count(JobPostingRecord.id))
            .join(JobBoardRecord)
            .where(JobBoardRecord.company == company)
        )
    return int(count or 0)


def a_greenhouse_company() -> str:
    return next(it.company for it in starter_companies() if it.address.platform == "greenhouse")


async def test_sweeps_of_an_empty_database_have_every_starter_company_read(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    listed = len(starter_companies())
    log = tmp_path / "quick.log"

    async with (
        worker(
            celery_app,
            log,
            NODE,
            "celery",
            STARTER_COMPANIES="true",
            BOARD_SWEEP_LIMIT=str(listed),
        ),
        worker(celery_app, tmp_path / "boards.log", BOARD_NODE, "boards"),
    ):
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "succeeded in")
        celery_app.send_task(SWEEP_BOARDS_TASK)

        async def all_read() -> bool:
            return await stored_and_read(database) == (listed, listed)

        await eventually(all_read, 60)
        assert await job_count(database, a_greenhouse_company()) == 1
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "succeeded in", 3)

    assert occurrences(log, f"Starter companies stored or named: {listed}") == 1
    assert occurrences(log, "Starter companies stored") == 1


async def test_starter_companies_are_stored_while_the_slow_queue_is_full(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    broker.rpush("boards", "waiting")
    log = tmp_path / "quick.log"

    async with worker(
        celery_app, log, NODE, "celery", STARTER_COMPANIES="true", BOARD_SWEEP_LIMIT="1"
    ):
        celery_app.send_task(SWEEP_BOARDS_TASK)
        await logged(log, "succeeded in")
        assert occurrences(log, "Due job boards not queued") == 1
        assert broker.llen("boards") == 1
        broker.delete("boards")

    assert await stored_and_read(database) == (len(starter_companies()), 0)
