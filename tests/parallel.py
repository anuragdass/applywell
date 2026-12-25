import os

import psycopg
import pytest
from psycopg import sql

from applywell.config import Settings

SHARED_REDIS_FIXTURES = frozenset({"broker", "celery_app"})


def use_a_database_of_its_own(worker: str) -> None:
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


def group_of(test: pytest.Function) -> str | None:
    # One group only: xdist joins two marks into a third group, which may get its own worker.
    if SHARED_REDIS_FIXTURES & set(test.fixturenames):
        return "redis"
    if hasattr(test.module, "async_playwright"):
        return "browser"
    return None


def keep_heavy_and_shared_tests_together(items: list[pytest.Item]) -> None:
    for item in items:
        if isinstance(item, pytest.Function) and (group := group_of(item)):
            item.add_marker(pytest.mark.xdist_group(group))
