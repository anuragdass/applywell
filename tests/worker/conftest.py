from collections.abc import Generator

import pytest
from celery import Celery
from redis import Redis

from applywell.config import Settings
from applywell.worker.factory import create_celery
from tests.worker.redis_client import redis_client


@pytest.fixture
def broker() -> Generator[Redis]:
    client = redis_client()
    client.flushdb()
    yield client
    client.close()


@pytest.fixture
def celery_app(settings: Settings) -> Celery:
    return create_celery(settings)
