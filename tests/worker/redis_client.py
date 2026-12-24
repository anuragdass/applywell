from redis import Redis

from job_agent.config import Settings
from job_agent.worker.broker import broker_url


def redis_client() -> Redis:
    return Redis.from_url(broker_url(Settings()), decode_responses=True)
