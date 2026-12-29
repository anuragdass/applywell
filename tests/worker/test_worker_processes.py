import asyncio
import contextlib
import os
import re
import signal
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from celery import Celery
from pydantic import BaseModel, TypeAdapter
from redis import Redis
from sqlalchemy import text

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.events import HEARTBEAT_CHANNEL, events_of_all_accounts_after, publish_event
from applywell.schemas.events import AgentStateChanged
from applywell.worker.factory import create_celery
from applywell.worker.runtime import WORKER_APPLICATION_NAME
from applywell.worker.tasks import HEARTBEAT_TASK, PRUNE_EVENTS_TASK, PRUNE_SESSIONS_TASK
from tests.conftest import count_connections, eventually
from tests.db.test_account_sessions import register, sign_in, stored_session_ids
from tests.tcp_link import TcpLink

NODE = "celery@probe"
FINISHED_TASK = r"\] (?:succeeded in|raised (?:un)?expected:)"
HEALTH_PROBE = """
import sys

from applywell.worker.health import main

try:
    main()
finally:
    heavy = ("sqlalchemy", "applywell.worker.tasks", "applywell.worker.app")
    print([name for name in heavy if name in sys.modules])
"""
LOG_SHOWN = 4000
WORKER_ENVIRONMENT = {
    "APPLICATION_FORM_TIMEOUT_SECONDS": "1",
    "PUSH_TIMEOUT_SECONDS": "1",
    "TASK_DEADLINE_SECONDS": "4",
    "TASK_SOFT_TIME_LIMIT_SECONDS": "5",
    "TASK_TIME_LIMIT_SECONDS": "20",
    "WORKER_SOFT_SHUTDOWN_SECONDS": "1",
    "EVENTS_RETENTION_COUNT": "2",
    "REMAP_SIGTERM": "SIGQUIT",
    "STARTER_COMPANIES": "false",
}


class RedisClientInfo(BaseModel):
    db: int


REDIS_CLIENTS = TypeAdapter(list[RedisClientInfo])


def end_of(log: Path) -> str:
    return log.read_text()[-LOG_SHOWN:]


@asynccontextmanager
async def celery_process(
    log: Path, *arguments: str, application: str = "applywell.worker.app", **environment: str
) -> AsyncGenerator[asyncio.subprocess.Process]:
    with log.open("ab") as output:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "celery",
            "--app",
            application,
            *arguments,
            env=os.environ | WORKER_ENVIRONMENT | environment,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    try:
        yield process
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 20)
        except TimeoutError as error:
            error.add_note(f"the worker did not stop:\n{end_of(log)}")
            raise
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)


@asynccontextmanager
async def running_worker(
    celery_app: Celery, log: Path, **environment: str
) -> AsyncGenerator[asyncio.subprocess.Process]:
    async with celery_process(
        log,
        "worker",
        "--include",
        "tests.worker.probe_tasks",
        "--hostname",
        NODE,
        **environment,
    ) as process:

        async def ready() -> bool:
            replies = await asyncio.to_thread(celery_app.control.ping, [NODE], 0.5)
            return bool(replies)

        await eventually(ready)
        yield process


def nothing_waits(broker: Redis) -> bool:
    queued = broker.llen("celery") or broker.llen("boards") or broker.llen("resumes")
    return not queued and not broker.hlen("unacked")


def outcomes(log: Path, outcome: str) -> int:
    return len(re.findall(outcome, log.read_text()))


async def drained(broker: Redis, log: Path, finished: int, outcome: str = FINISHED_TASK) -> None:
    # A message is in neither place between being taken and being recorded as unacknowledged,
    # so the outcomes come first and only then is an empty broker proof of anything.
    async def done() -> bool:
        return outcomes(log, outcome) >= finished and nothing_waits(broker)

    await eventually(done, 90)


async def quiet(broker: Redis, looks: int = 20) -> None:
    # For stopping a worker whose tasks are not counted: one empty look can miss a taken message.
    empty_looks = 0

    async def stayed_empty() -> bool:
        nonlocal empty_looks
        empty_looks = empty_looks + 1 if nothing_waits(broker) else 0
        return empty_looks >= looks

    await eventually(stayed_empty, 90)


async def run_health_probe(node: str) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        HEALTH_PROBE,
        node,
        env=os.environ | {"REDIS_TIMEOUT_SECONDS": "1"},
        stdout=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(20):
        output, _ = await process.communicate()
    return process.returncode, output.decode().strip()


async def busy_worker_connections(database: Database) -> int:
    async with database.unit_of_work() as session:
        count = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() "
                "AND application_name = :name AND state <> 'idle'"
            ),
            {"name": WORKER_APPLICATION_NAME},
        )
    return int(count or 0)


def own_redis_clients(broker: Redis, settings: Settings) -> int:
    # The server lists the clients of every database, those of other test workers too.
    clients = REDIS_CLIENTS.validate_python(broker.client_list())
    return sum(client.db == settings.redis_database for client in clients)


async def test_a_worker_on_another_redis_database_is_out_of_reach(
    settings: Settings, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    other = 1 if settings.redis_database == 0 else 0
    other_app = create_celery(settings.model_copy(update={"redis_database": other}))
    node = "twin@probe"
    workers = [(celery_app, tmp_path / "own.log"), (other_app, tmp_path / "other.log")]

    async def answers(app: Celery) -> int:
        replies = await asyncio.to_thread(app.control.ping, timeout=1)
        return len(replies or [])

    async with (
        celery_process(workers[0][1], "worker", "--hostname", node),
        celery_process(workers[1][1], "worker", "--hostname", node, REDIS_DATABASE=str(other)),
    ):
        for app, _ in workers:

            async def alone(app: Celery = app) -> bool:
                return await answers(app) == 1

            await eventually(alone)
        for (app, _), task_id in zip(workers, ("revoked-here", "revoked-there"), strict=True):
            await asyncio.to_thread(app.control.revoke, task_id)
        # A worker answers in order, so what was broadcast before has reached it by now.
        for app, _ in workers:
            assert await answers(app) == 1

    own, others = (log.read_text() for _, log in workers)
    assert "revoked-here" in own
    assert "revoked-there" not in own
    assert "revoked-there" in others
    assert "revoked-here" not in others


async def test_many_tasks_failures_and_time_limits_leak_no_connections(
    database: Database,
    settings: Settings,
    broker: Redis,
    celery_app: Celery,
    tmp_path: Path,
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        for _ in range(20):
            celery_app.send_task(HEARTBEAT_TASK)
            celery_app.send_task("probe.sleep", args=[0.05])
        await drained(broker, log, 40)
        postgres_baseline = await count_connections(database, WORKER_APPLICATION_NAME)
        redis_baseline = own_redis_clients(broker, settings)

        for number in range(400):
            celery_app.send_task((HEARTBEAT_TASK, PRUNE_EVENTS_TASK)[number % 2])
        for _ in range(50):
            celery_app.send_task("probe.fail")
        for _ in range(4):
            celery_app.send_task("probe.sleep", args=[30])
        await drained(broker, log, 494)
        celery_app.send_task(HEARTBEAT_TASK)
        await drained(broker, log, 495)

        async def back_to_baseline() -> bool:
            return (
                await busy_worker_connections(database) == 0
                and await count_connections(database, WORKER_APPLICATION_NAME) <= postgres_baseline
                and own_redis_clients(broker, settings) <= redis_baseline
            )

        await eventually(back_to_baseline)

    output = log.read_text()
    assert postgres_baseline <= settings.worker_concurrency * (
        settings.worker_db_pool_size + settings.worker_db_max_overflow
    )
    assert output.count("raised unexpected: DataError") == 50
    assert output.count("raised unexpected: TimeoutError") == 4
    assert settings.postgres_password.get_secret_value() not in output
    assert settings.redis_password.get_secret_value() not in output


async def test_a_task_the_database_refuses_logs_the_constraint_and_not_the_row(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        celery_app.send_task("probe.refused_row")
        await drained(broker, log, 1)

    output = log.read_text()
    assert "raised unexpected: IntegrityError" in output
    assert "uq_accounts_email" in output
    assert "secretsmith" not in output.lower()


async def test_timed_out_tasks_leave_the_children_able_to_run_the_next_one(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(
        celery_app,
        log,
        TASK_DEADLINE_SECONDS="0.3",
        APPLICATION_FORM_TIMEOUT_SECONDS="0.2",
        PUSH_TIMEOUT_SECONDS="0.2",
    ):
        for _ in range(20):
            celery_app.send_task("probe.many_queries")
        for _ in range(4):
            celery_app.send_task("probe.sleep", args=[0.01])
        await drained(broker, log, 24)

        async def idle() -> bool:
            return await busy_worker_connections(database) == 0

        await eventually(idle)

    output = log.read_text()
    assert output.count("raised unexpected: TimeoutError") == 20
    assert output.count("raised unexpected") == 20
    assert output.count("succeeded in") == 4
    assert "Hard time limit" not in output


async def test_the_soft_limit_stops_a_task_that_blocks_the_loop(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        for _ in range(2):
            celery_app.send_task("probe.block")
        for _ in range(4):
            celery_app.send_task("probe.sleep", args=[0.01])
        await drained(broker, log, 6)

    output = log.read_text()
    assert output.count("raised unexpected: SoftTimeLimitExceeded") == 2
    assert output.count("succeeded in") == 4


async def test_a_killed_child_has_its_task_delivered_again(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        celery_app.send_task("probe.attempt", args=["killed", 1.5])

        async def started() -> bool:
            return bool(broker.get("killed:pid"))

        await eventually(started)
        os.kill(int(str(broker.get("killed:pid"))), signal.SIGKILL)

        async def completed() -> bool:
            return broker.get("killed:completed") == "2"

        await eventually(completed)
        await drained(broker, log, 1)


async def test_stopping_a_worker_puts_its_unfinished_task_back(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log) as worker:
        celery_app.send_task("probe.attempt", args=["stopped", 1.8])

        async def started() -> bool:
            return bool(broker.get("stopped:pid"))

        await eventually(started)
        worker.terminate()
        await asyncio.wait_for(worker.wait(), 15)

    assert broker.llen("celery") == 1
    async with running_worker(celery_app, log):

        async def completed() -> bool:
            return broker.get("stopped:completed") == "2"

        await eventually(completed)


async def test_beat_sends_heartbeats_and_answers_while_it_schedules(
    database: Database,
    settings: Settings,
    broker: Redis,
    celery_app: Celery,
    tmp_path: Path,
) -> None:
    listener = await psycopg.AsyncConnection.connect(
        host=settings.postgres_host,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        dbname=settings.postgres_db,
        autocommit=True,
    )
    async with (
        listener,
        running_worker(celery_app, tmp_path / "worker.log"),
        celery_process(
            tmp_path / "beat.log",
            "beat",
            "--schedule",
            str(tmp_path / "schedule"),
            HEARTBEAT_INTERVAL_SECONDS="0.5",
        ) as beat,
    ):
        await listener.execute(f"LISTEN {HEARTBEAT_CHANNEL}")
        beats = [notification async for notification in listener.notifies(timeout=20, stop_after=2)]
        assert len(beats) >= 2

        async def answers() -> bool:
            nodes = [f"celerybeat@{os.uname().nodename}"]
            return bool(await asyncio.to_thread(celery_app.control.ping, nodes, 0.5))

        await eventually(answers)
        os.kill(beat.pid, signal.SIGSTOP)
        assert not await answers()
        os.kill(beat.pid, signal.SIGCONT)


async def test_pruning_applies_the_retention_setting(
    database: Database, account_id: UUID, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    async with database.unit_of_work() as session:
        for _ in range(5):
            await publish_event(session, account_id, AgentStateChanged(paused=True))

    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        celery_app.send_task(PRUNE_EVENTS_TASK)
        celery_app.send_task(PRUNE_EVENTS_TASK)
        await drained(broker, log, 2)

    async with database.unit_of_work() as session:
        assert [event.id for event in await events_of_all_accounts_after(session, 0)] == [4, 5]


async def test_pruning_in_a_worker_removes_only_expired_sessions(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    account = await register(database)
    other = await register(database, "other@example.com")
    kept = set()
    for owner in (account, other):
        await sign_in(database, owner, timedelta(seconds=-1))
        _, live = await sign_in(database, owner)
        kept.add(live.id)

    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log):
        celery_app.send_task(PRUNE_SESSIONS_TASK)
        celery_app.send_task(PRUNE_SESSIONS_TASK)
        await drained(broker, log, 2)

    assert await stored_session_ids(database) == kept
    assert "raised unexpected" not in log.read_text()


async def test_beat_has_expired_sessions_removed(
    database: Database, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    account = await register(database)
    await sign_in(database, account, timedelta(seconds=-1))
    _, live = await sign_in(database, account)

    async def pruned() -> bool:
        return await stored_session_ids(database) == {live.id}

    async with (
        running_worker(celery_app, tmp_path / "worker.log"),
        celery_process(
            tmp_path / "beat.log",
            "beat",
            "--schedule",
            str(tmp_path / "schedule"),
            SESSIONS_PRUNE_INTERVAL_SECONDS="1",
        ),
    ):
        await eventually(pruned)


@pytest.mark.parametrize("task", [PRUNE_EVENTS_TASK, PRUNE_SESSIONS_TASK])
async def test_a_cleanup_that_cannot_reach_the_database_is_retried_then_recorded(
    broker: Redis, settings: Settings, celery_app: Celery, tmp_path: Path, task: str
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log, POSTGRES_PORT="1", PRUNE_MAX_RETRIES="2"):
        celery_app.send_task(task)

        async def gave_up() -> bool:
            return "raised unexpected: OperationalError" in log.read_text()

        await eventually(gave_up, 40)
        await drained(broker, log, 1)

    output = log.read_text()
    assert output.count("retry: Retry in") == 2
    assert output.count("raised unexpected") == 1
    assert settings.postgres_password.get_secret_value() not in output


async def test_the_health_probe_succeeds_only_while_its_node_answers(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    assert await run_health_probe("celery") == (1, "[]")

    async with celery_process(tmp_path / "worker.log", "worker"):

        async def answering() -> bool:
            return await run_health_probe("celery") == (0, "[]")

        await eventually(answering)
    assert await run_health_probe("celerybeat") == (1, "[]")


async def test_a_heartbeat_that_cannot_reach_the_database_logs_no_traceback(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "worker.log"
    async with running_worker(celery_app, log, POSTGRES_PORT="1", LOG_LEVEL="WARNING"):
        for _ in range(3):
            celery_app.send_task(HEARTBEAT_TASK)
        await drained(broker, log, 3, "Heartbeat not sent")

    output = log.read_text()
    warning = "WARNING applywell.worker.tasks Heartbeat not sent, the database is unreachable"
    assert output.count(f"{warning} (OperationalError)") == 3
    assert "Traceback" not in output
    assert "ERROR" not in output


async def test_a_beat_that_loses_the_broker_logs_one_line_per_failure(
    settings: Settings, broker: Redis, tmp_path: Path
) -> None:
    log = tmp_path / "beat.log"
    async with (
        TcpLink(settings.redis_host, settings.redis_port) as link,
        celery_process(
            log,
            "beat",
            "--schedule",
            str(tmp_path / "schedule"),
            HEARTBEAT_INTERVAL_SECONDS="0.5",
            REDIS_HOST="127.0.0.1",
            REDIS_PORT=str(link.port),
        ),
    ):

        async def publishing() -> bool:
            return bool(broker.llen("celery"))

        await eventually(publishing)
        link.cut()

        async def failed_twice() -> bool:
            return log.read_text().count("Couldn't apply scheduled task heartbeat") >= 2

        await eventually(failed_twice, 40)

    output = log.read_text()
    assert "WARNING celery.beat Couldn't apply scheduled task heartbeat" in output
    assert "Traceback" not in output.split("Couldn't apply scheduled task", 1)[1]
    assert "Message Error" not in output
