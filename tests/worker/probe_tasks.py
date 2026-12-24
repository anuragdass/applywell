import os
import time

from celery import shared_task
from redis import Redis
from sqlalchemy import text

from job_agent.worker.runtime import WorkerRuntime, run_in_worker
from tests.worker.redis_client import redis_client


async def sleep_in_database(runtime: WorkerRuntime, seconds: float) -> None:
    async with runtime.database.unit_of_work() as session:
        await session.execute(text("SELECT pg_sleep(:seconds)"), {"seconds": seconds})


@shared_task(name="probe.sleep")
def sleep(seconds: float) -> None:
    run_in_worker(lambda runtime: sleep_in_database(runtime, seconds))


async def fail_in_database(runtime: WorkerRuntime) -> None:
    async with runtime.database.unit_of_work() as session:
        await session.execute(text("SELECT 1 / 0"))


@shared_task(name="probe.fail")
def fail() -> None:
    run_in_worker(fail_in_database)


@shared_task(name="probe.attempt")
def attempt(key: str, seconds: float) -> None:
    client: Redis = redis_client()
    number = client.incr(f"{key}:attempts")
    client.set(f"{key}:pid", os.getpid())
    if number == 1:
        run_in_worker(lambda runtime: sleep_in_database(runtime, seconds))
    client.set(f"{key}:completed", number)


async def query_without_end(runtime: WorkerRuntime) -> None:
    while True:
        async with runtime.database.unit_of_work() as session:
            await session.execute(text("SELECT 1"))


@shared_task(name="probe.many_queries")
def many_queries() -> None:
    run_in_worker(query_without_end)


async def block_the_loop(_: WorkerRuntime) -> None:
    time.sleep(30)  # noqa: ASYNC251


@shared_task(name="probe.block")
def block() -> None:
    run_in_worker(block_the_loop)
