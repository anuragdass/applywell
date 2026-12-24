from redis import Redis

from applywell.config import Settings
from applywell.worker.broker import broker_url


def redis_client() -> Redis:
    return Redis.from_url(broker_url(Settings()), decode_responses=True)
