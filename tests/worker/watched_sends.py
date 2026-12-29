import psycopg
import pytest
from kombu.transport.redis import Channel

from applywell.config import Settings
from applywell.worker.queues import BOARD_QUEUE
from applywell.worker.runtime import WORKER_APPLICATION_NAME
from tests.worker.redis_client import redis_client

_put = Channel._put


def _open_transactions() -> int:
    settings = Settings()
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        dbname=settings.postgres_db,
    ) as connection:
        row = connection.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() AND application_name = %s AND state <> 'idle'",
            (WORKER_APPLICATION_NAME,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _watch(channel: Channel, queue: str, message: object, **options: object) -> None:
    if queue == BOARD_QUEUE:
        redis_client().rpush("sends:open-transactions", _open_transactions())
    _put(channel, queue, message, **options)


pytest.MonkeyPatch().setattr(Channel, "_put", _watch)
