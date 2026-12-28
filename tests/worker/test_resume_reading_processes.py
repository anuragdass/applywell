import asyncio
import json
import os
import re
import signal
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest
from celery import Celery
from redis import Redis
from sqlalchemy import select, text, update

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import ResumeRecord
from applywell.schemas.stored_resumes import ReadingFailure
from applywell.services.profile import read_facts_including_unconfirmed
from applywell.worker.resume_tasks import READ_RESUME_TASK, SWEEP_RESUMES_TASK
from applywell.worker.tasks import HEARTBEAT_TASK, REFRESH_BOARD_TASK
from tests.clients.model_server import ModelServer, model_server
from tests.conftest import add_account, database_time, eventually
from tests.services.reading_samples import (
    ANSWER,
    ITEMS,
    PRIVATE_WORDS,
    StoredReading,
    assert_due_in,
    stored_reading,
    upload,
)
from tests.tcp_link import TcpLink
from tests.worker.redis_client import redis_client
from tests.worker.test_board_refresh_processes import add_named, logged
from tests.worker.test_worker_processes import NODE, celery_process, quiet

SLOW_NODE = "slow@probe"
LIMITS = {
    "LLM_TIMEOUT_SECONDS": "3",
    "SLOW_TASK_DEADLINE_SECONDS": "25",
    "SLOW_TASK_SOFT_TIME_LIMIT_SECONDS": "26",
    "SLOW_TASK_TIME_LIMIT_SECONDS": "27",
    "FEED_TIMEOUT_SECONDS": "6",
    "WORKDAY_DETAILS_SECONDS": "0",
    "BOARD_REFRESH_LEASE_SECONDS": "28",
    "RESUME_READING_LEASE_SECONDS": "28",
    "RESUME_SWEEP_INTERVAL_SECONDS": "1",
    "LOG_LEVEL": "DEBUG",
}
SLOWER_THAN_THE_TIMEOUT = 60
SWEEPS_WATCHED = 6


@pytest.fixture
def server() -> Generator[ModelServer]:
    with model_server() as server:
        server.tool_name = "ResumeAnswer"
        server.answer = json.dumps(ANSWER)
        server.items = json.dumps({"items": [{"text": item, "kind": "skill"} for item in ITEMS]})
        yield server


def ai_at(server: ModelServer) -> dict[str, str]:
    return {
        "LLM_MODEL": "openai:made-up-model",
        "LLM_API_KEY": "a-key",
        "LLM_BASE_URL": f"{server.url}/v1",
    }


@asynccontextmanager
async def slow_worker(
    celery_app: Celery,
    log: Path,
    server: ModelServer,
    probe: str | None = None,
    **environment: str,
) -> AsyncGenerator[asyncio.subprocess.Process]:
    include = ("--include", probe) if probe else ()
    async with celery_process(
        log,
        "worker",
        *include,
        "--hostname",
        SLOW_NODE,
        "--queues",
        "slow,resumes,postings,applications",
        "--concurrency",
        "1",
        **LIMITS | ai_at(server) | environment,
    ) as process:

        async def ready() -> bool:
            return bool(await asyncio.to_thread(celery_app.control.ping, [SLOW_NODE], 0.5))

        await eventually(ready)
        yield process
        if process.returncode is None:
            await settled()


async def settled() -> None:
    # A worker stopped before it has settled its tasks can hang in its soft shutdown.
    with redis_client() as broker:
        await quiet(broker)


@asynccontextmanager
async def quick_worker(celery_app: Celery, log: Path) -> AsyncGenerator[None]:
    async with celery_process(log, "worker", "--hostname", NODE, "--queues", "celery", **LIMITS):

        async def ready() -> bool:
            return bool(await asyncio.to_thread(celery_app.control.ping, [NODE], 0.5))

        await eventually(ready)
        yield
        await settled()


@dataclass(frozen=True)
class Rig:
    database: Database
    account_id: UUID
    broker: Redis
    celery_app: Celery
    server: ModelServer
    folder: Path

    def send_reading(self, resume_id: UUID) -> None:
        self.celery_app.send_task(READ_RESUME_TASK, args=[str(resume_id)])


@pytest.fixture
async def rig(
    database: Database, broker: Redis, celery_app: Celery, server: ModelServer, tmp_path: Path
) -> Rig:
    account_id = await add_account(database)
    return Rig(database, account_id, broker, celery_app, server, tmp_path)


async def stored_when(database: Database, resume_id: UUID, **expected: object) -> StoredReading:
    async def reached() -> bool:
        stored = await stored_reading(database, resume_id)
        return all(getattr(stored, name) == value for name, value in expected.items())

    await eventually(reached, 60)
    return await stored_reading(database, resume_id)


async def read_successfully(database: Database, resume_id: UUID) -> StoredReading:
    async def read() -> bool:
        return (await stored_reading(database, resume_id)).read_at is not None

    await eventually(read, 60)
    return await stored_reading(database, resume_id)


async def asked(server: ModelServer, times: int = 1) -> None:
    async def received() -> bool:
        return len(server.requests) >= times

    await eventually(received, 40)


async def end_lease(database: Database, resume_id: UUID) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ResumeRecord)
            .where(ResumeRecord.id == resume_id)
            .values(next_reading_at=ResumeRecord.uploaded_at, leased_until=None)
        )


async def kill(worker: asyncio.subprocess.Process) -> None:
    os.killpg(worker.pid, signal.SIGKILL)
    await worker.wait()


def assert_no_resume_data(*logs: Path) -> None:
    for log in logs:
        output = log.read_text()
        for word in PRIVATE_WORDS:
            assert word not in output, f"{log.name} holds {word!r}"


async def test_the_sweep_alone_gets_a_pdf_and_a_word_file_read(rig: Rig) -> None:
    other_id = await add_account(rig.database, "other@example.com")
    resumes = [
        await upload(rig.database, rig.account_id, "pdf"),
        await upload(rig.database, other_id, "docx"),
    ]
    logs = [rig.folder / name for name in ("quick.log", "slow.log", "beat.log")]

    async with (
        quick_worker(rig.celery_app, logs[0]),
        slow_worker(rig.celery_app, logs[1], rig.server),
        celery_process(logs[2], "beat", "--schedule", str(rig.folder / "schedule"), **LIMITS),
    ):
        for resume_id in resumes:
            stored = await read_successfully(rig.database, resume_id)
            assert stored.facts is not None
            assert [skill.value for skill in stored.facts.skills] == ["Pruning", "Grafting"]
            assert stored.failure is None
        for owner in (rig.account_id, other_id):
            offered = await read_facts_including_unconfirmed(owner, database=rig.database)
            assert len(offered) == 3
            assert [fact.confirmed_at for fact in offered] == [None] * 3
        await logged(logs[1], "succeeded in", 2)

    assert len(rig.server.requests) == 4
    assert_no_resume_data(*logs)


async def test_two_deliveries_and_two_workers_read_a_resume_once(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = 1
    logs = (rig.folder / "first.log", rig.folder / "second.log")
    for _ in range(4):
        rig.send_reading(resume_id)

    async with (
        slow_worker(rig.celery_app, logs[0], rig.server),
        celery_process(
            logs[1],
            "worker",
            "--hostname",
            "second@probe",
            "--queues",
            "resumes",
            "--concurrency",
            "1",
            **LIMITS | ai_at(rig.server),
        ),
    ):
        await read_successfully(rig.database, resume_id)

        async def all_delivered() -> bool:
            return sum(log.read_text().count("succeeded in") for log in logs) == 4

        await eventually(all_delivered)
        await settled()

    assert len(rig.server.requests) == 2


async def test_a_used_up_quota_is_waited_out_as_the_provider_says(rig: Rig) -> None:
    rig.server.status = 429
    rig.server.headers = [("retry-after", "3600")]
    rig.server.error = {"message": "Rate limit reached for Asha Testperson"}
    resume_id = await upload(rig.database, rig.account_id)
    log = rig.folder / "slow.log"

    async with slow_worker(rig.celery_app, log, rig.server):
        since = await database_time(rig.database)
        rig.send_reading(resume_id)
        await logged(log, "succeeded in")

    await assert_due_in(rig.database, resume_id, 3600, attempts_spent=0, since=since)
    warning = f"WARNING applywell.worker.resume_tasks Resume {resume_id} not read (QuotaUsedUpError"
    assert log.read_text().count(warning) == 1
    assert "Traceback" not in log.read_text()
    assert_no_resume_data(log)


async def test_a_quota_that_names_no_time_to_wait_is_not_asked_again_at_every_sweep(
    rig: Rig,
) -> None:
    rig.server.status = 429
    rig.server.headers = [("retry-after", "0")]
    resume_id = await upload(rig.database, rig.account_id)
    log = rig.folder / "slow.log"

    async with (
        quick_worker(rig.celery_app, rig.folder / "quick.log"),
        slow_worker(rig.celery_app, log, rig.server, LLM_MAX_RETRIES="0"),
        celery_process(
            rig.folder / "beat.log",
            "beat",
            "--schedule",
            str(rig.folder / "schedule"),
            **LIMITS,
        ),
    ):
        await logged(log, "succeeded in")
        await asyncio.sleep(SWEEPS_WATCHED * float(LIMITS["RESUME_SWEEP_INTERVAL_SECONDS"]))

    assert len(rig.server.requests) == 1
    stored = await stored_reading(rig.database, resume_id)
    assert (stored.failure, stored.unfinished_claims) == (None, 0)
    swept = rf"{SWEEP_RESUMES_TASK}\[\S+\] succeeded"
    assert len(re.findall(swept, (rig.folder / "quick.log").read_text())) >= SWEEPS_WATCHED / 2


@pytest.mark.parametrize(
    ("status", "cause"), [(503, "HTTP 503"), (401, "HTTP 401")], ids=["outage", "refused key"]
)
async def test_a_provider_that_does_not_serve_makes_the_resume_wait_with_one_plain_warning(
    rig: Rig, status: int, cause: str
) -> None:
    rig.server.status = status
    rig.server.error = {"message": "Asha Testperson"}
    resume_id = await upload(rig.database, rig.account_id)
    log = rig.folder / "slow.log"

    async with slow_worker(rig.celery_app, log, rig.server, LLM_MAX_RETRIES="0"):
        since = await database_time(rig.database)
        rig.send_reading(resume_id)
        await logged(log, "succeeded in")

    await assert_due_in(rig.database, resume_id, 60, attempts_spent=0, since=since)
    [warning] = [line for line in log.read_text().splitlines() if "WARNING applywell" in line]
    assert warning.endswith(f"Resume {resume_id} not read (ModelProviderError, {cause})")
    assert_no_resume_data(log)


@pytest.mark.parametrize("phase", ["parsing", "model call", "saving"])
async def test_a_worker_killed_in_any_phase_leaves_the_reading_to_be_made_again(
    rig: Rig, phase: str
) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    probe = "tests.worker.slow_reader" if phase == "parsing" else None
    delays = {"parsing": 0, "model call": SLOWER_THAN_THE_TIMEOUT, "saving": 1}
    rig.server.delay_seconds = delays[phase]
    rig.send_reading(resume_id)

    async with slow_worker(rig.celery_app, rig.folder / "first.log", rig.server, probe) as first:
        if phase == "parsing":

            async def parsing() -> bool:
                return bool(rig.broker.get("parse:pid"))

            await eventually(parsing)
            await kill(first)
        elif phase == "model call":
            await asked(rig.server)
            await kill(first)
        else:
            await asked(rig.server)
            async with rig.database.unit_of_work() as session:
                await session.execute(
                    select(ResumeRecord.id).where(ResumeRecord.id == resume_id).with_for_update()
                )

                async def saving() -> bool:
                    async with rig.database.unit_of_work() as other:
                        return bool(
                            await other.scalar(
                                text(
                                    "SELECT count(*) FROM pg_stat_activity "
                                    "WHERE datname = current_database() "
                                    "AND wait_event_type = 'Lock' AND query LIKE 'UPDATE resumes%'"
                                )
                            )
                        )

                await eventually(saving)
                await kill(first)

    interrupted = await stored_reading(rig.database, resume_id)
    assert (interrupted.read_at, interrupted.unfinished_claims) == (None, 1)
    assert interrupted.leased_until is not None
    rig.server.delay_seconds = 0
    rig.broker.delete("celery", "slow", "resumes", "unacked", "unacked_index")
    # One case waits for the lease to run out by itself; the others end it at once.
    if phase != "model call":
        await end_lease(rig.database, resume_id)

    async with (
        quick_worker(rig.celery_app, rig.folder / "quick.log"),
        slow_worker(rig.celery_app, rig.folder / "second.log", rig.server, probe),
    ):

        async def swept_and_read() -> bool:
            rig.celery_app.send_task(SWEEP_RESUMES_TASK)
            await asyncio.sleep(0.5)
            return (await stored_reading(rig.database, resume_id)).read_at is not None

        await eventually(swept_and_read, 60)

    assert (await stored_reading(rig.database, resume_id)).unfinished_claims == 0


async def test_a_reading_killed_every_time_is_given_up_as_interrupted(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = SLOWER_THAN_THE_TIMEOUT
    attempts = {"RESUME_READING_MAX_ATTEMPTS": "2"}
    log = rig.folder / "slow.log"

    for attempt in (1, 2):
        rig.send_reading(resume_id)
        async with slow_worker(rig.celery_app, log, rig.server, **attempts) as worker:
            await asked(rig.server, attempt)
            await kill(worker)
        rig.broker.delete("resumes", "unacked", "unacked_index")
        await end_lease(rig.database, resume_id)

    async with slow_worker(rig.celery_app, log, rig.server, **attempts):
        rig.send_reading(resume_id)
        stored = await stored_when(
            rig.database, resume_id, failure=ReadingFailure.INTERRUPTED_TOO_OFTEN
        )
        await logged(log, f"Resume {resume_id} not read (interrupted_too_often)")

    assert (stored.unfinished_claims, stored.next_reading_at) == (0, None)
    assert len(rig.server.requests) == 2
    assert_no_resume_data(log)


async def test_a_run_past_its_deadline_is_one_attempt_and_stays_loud(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = SLOWER_THAN_THE_TIMEOUT
    log = rig.folder / "slow.log"

    async with slow_worker(
        rig.celery_app,
        log,
        rig.server,
        LLM_MAX_RETRIES="10",
        RESUME_READING_MAX_ATTEMPTS="1",
    ):
        rig.send_reading(resume_id)
        await logged(log, "raised unexpected: TimeoutError")

    stored = await stored_reading(rig.database, resume_id)
    assert stored.failure == ReadingFailure.READING_TIMED_OUT
    assert_no_resume_data(log)


async def test_a_run_that_blocks_past_the_soft_limit_is_recorded_as_timed_out(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    log = rig.folder / "slow.log"

    async with slow_worker(rig.celery_app, log, rig.server, "tests.worker.blocking_reader"):
        rig.send_reading(resume_id)
        await logged(log, "raised unexpected: SoftTimeLimitExceeded")

    stored = await stored_reading(rig.database, resume_id)
    assert (stored.failure, stored.unfinished_claims, stored.leased_until) == (None, 1, None)


@pytest.mark.parametrize("last_attempt", [False, True], ids=["to be retried", "given up"])
async def test_an_unexpected_error_is_loud_recorded_and_free_of_the_resume(
    rig: Rig, last_attempt: bool
) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    log = rig.folder / "slow.log"
    attempts = {"RESUME_READING_MAX_ATTEMPTS": "1" if last_attempt else "3"}

    async with slow_worker(
        rig.celery_app, log, rig.server, "tests.worker.breaking_reader", **attempts
    ):
        rig.send_reading(resume_id)
        await logged(log, "raised unexpected: ResumeReadingBrokeError('KeyError')")

    stored = await stored_reading(rig.database, resume_id)
    assert stored.leased_until is None
    assert stored.failure == (ReadingFailure.INTERNAL_ERROR if last_attempt else None)
    assert "breaking_reader.py" in log.read_text()
    assert_no_resume_data(log)


async def test_quick_tasks_go_on_while_a_resume_is_read(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = SLOWER_THAN_THE_TIMEOUT
    quick, slow = rig.folder / "quick.log", rig.folder / "slow.log"

    async with quick_worker(rig.celery_app, quick), slow_worker(rig.celery_app, slow, rig.server):
        rig.send_reading(resume_id)
        await asked(rig.server)
        rig.celery_app.send_task(HEARTBEAT_TASK)
        await logged(quick, "succeeded in")
        assert "succeeded in" not in slow.read_text()
        await logged(slow, "succeeded in")


async def test_a_database_lost_during_a_reading_logs_one_warning_and_loses_nothing(
    rig: Rig, settings: Settings
) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = 1.5
    log = rig.folder / "slow.log"

    async with TcpLink(settings.postgres_host, settings.postgres_port) as link:
        through_the_link = {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_PORT": str(link.port)}
        async with slow_worker(rig.celery_app, log, rig.server, **through_the_link):
            rig.send_reading(resume_id)
            await asked(rig.server)
            link.cut()
            await logged(log, "raised expected: OperationalError")

    output = log.read_text()
    reason = "the database did not complete the work (OperationalError)"
    warning = f"Resume {resume_id} not read, {reason}"
    assert output.count(warning) == 1
    assert "raised unexpected" not in output
    stored = await stored_reading(rig.database, resume_id)
    assert (stored.read_at, stored.unfinished_claims) == (None, 1)
    assert stored.leased_until is not None
    assert_no_resume_data(log)


async def test_a_broker_emptied_after_the_claim_does_not_stop_the_reading(rig: Rig) -> None:
    resume_id = await upload(rig.database, rig.account_id)
    rig.server.delay_seconds = 1.5

    async with slow_worker(rig.celery_app, rig.folder / "slow.log", rig.server):
        rig.send_reading(resume_id)
        await asked(rig.server)
        rig.broker.flushdb()
        await read_successfully(rig.database, resume_id)


async def test_a_resume_waits_for_one_job_board_read_at_most(rig: Rig) -> None:
    boards = [await add_named(rig.database, f"orchard-{number}") for number in range(5)]
    resume_id = await upload(rig.database, rig.account_id)
    for board_id in boards:
        rig.celery_app.send_task(REFRESH_BOARD_TASK, args=[str(board_id)])
    rig.send_reading(resume_id)
    assert (rig.broker.llen("slow"), rig.broker.llen("resumes")) == (5, 1)
    log = rig.folder / "slow.log"

    async with slow_worker(rig.celery_app, log, rig.server, "tests.worker.fake_feeds"):
        await logged(log, "succeeded in", 6)

    finished = [line for line in log.read_text().splitlines() if "succeeded in" in line]
    [position] = [number for number, line in enumerate(finished) if READ_RESUME_TASK in line]
    assert position <= 1


async def test_the_sweep_adds_nothing_while_resumes_still_wait_in_the_queue(
    database: Database, account_id: UUID, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    other_id = await add_account(database, "other@example.com")
    third_id = await add_account(database, "third@example.com")
    for owner in (account_id, other_id, third_id):
        await upload(database, owner)
    log = tmp_path / "quick.log"

    async with quick_worker(celery_app, log):

        async def sweep(number: int) -> None:
            celery_app.send_task(SWEEP_RESUMES_TASK)
            await logged(log, "succeeded in", number)

        for number in (1, 2, 3):
            await sweep(number)
        assert broker.llen("resumes") == 3
        broker.delete("resumes")
        await sweep(4)
        assert broker.llen("resumes") == 3
        broker.delete("resumes")


async def test_a_sweep_takes_no_more_than_its_limit(
    database: Database, account_id: UUID, broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    other_id = await add_account(database, "other@example.com")
    for owner in (account_id, other_id):
        await upload(database, owner)
    log = tmp_path / "quick.log"

    async with celery_process(
        log, "worker", "--hostname", NODE, "--queues", "celery", RESUME_SWEEP_LIMIT="1"
    ):
        celery_app.send_task(SWEEP_RESUMES_TASK)
        await logged(log, "succeeded in")
        assert broker.llen("resumes") == 1
        broker.delete("resumes")
        await settled()


async def test_a_sweep_that_cannot_reach_the_database_logs_one_warning(
    broker: Redis, celery_app: Celery, tmp_path: Path
) -> None:
    log = tmp_path / "quick.log"

    async with celery_process(
        log, "worker", "--hostname", NODE, "--queues", "celery", POSTGRES_PORT="1"
    ):
        celery_app.send_task(SWEEP_RESUMES_TASK)
        await logged(log, "raised expected: OperationalError")
        await settled()

    output = log.read_text()
    assert output.count("Due resumes not read, the database is unreachable") == 1
    assert "Traceback" not in output
