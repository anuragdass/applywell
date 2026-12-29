import os
from itertools import cycle
from typing import Final

import psycopg
import pytest
from psycopg import sql
from pydantic import BaseModel, PositiveInt
from redis import Redis

from applywell.config import Settings
from applywell.worker.broker import broker_url

_WITH_PROCESSES_AT_ONCE: Final = 6


class RedisServer(BaseModel):
    databases: PositiveInt


def refuse_more_workers_than_redis_databases(workers: int) -> None:
    settings = Settings()
    with Redis.from_url(
        broker_url(settings),
        decode_responses=True,
        socket_connect_timeout=settings.redis_timeout_seconds,
        socket_timeout=settings.redis_timeout_seconds,
    ) as client:
        server = RedisServer.model_validate(client.config_get("databases"))
    if workers >= server.databases:
        raise pytest.UsageError(
            f"{workers} test workers need {workers + 1} Redis databases, one each and a spare one, "
            f"but the server has {server.databases}. Run with -n {server.databases - 1} or fewer."
        )


def use_databases_of_its_own(worker: str) -> None:
    settings = Settings()
    name = f"{settings.postgres_db}_{worker}"
    database = sql.Identifier(name)
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        dbname=settings.postgres_db,
        connect_timeout=settings.db_connect_timeout_seconds,
        autocommit=True,
    ) as connection:
        connection.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(database))
        connection.execute(sql.SQL("CREATE DATABASE {}").format(database))
    os.environ["POSTGRES_DB"] = name
    # Database 0 stays free for the test that runs a second worker beside its own.
    os.environ["REDIS_DATABASE"] = str(int(worker.removeprefix("gw")) + 1)


def share_out_slow_tests(items: list[pytest.Item]) -> None:
    """A browser stays busy with one module. More tests with worker processes of their own at once
    than this would take the processor from each other until they run out of time."""
    turn = cycle(range(_WITH_PROCESSES_AT_ONCE))
    for item in items:
        if not isinstance(item, pytest.Function):
            continue
        module = item.module.__name__
        if module.endswith("_processes"):
            item.add_marker(pytest.mark.xdist_group(f"processes-{next(turn)}"))
        elif hasattr(item.module, "async_playwright"):
            item.add_marker(pytest.mark.xdist_group(module))
