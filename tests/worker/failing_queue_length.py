import pytest
from kombu.transport.redis import Channel
from redis.exceptions import ConnectionError as BrokerConnectionError

from applywell.worker.queues import BOARD_QUEUE

_read_length = Channel._size
_failed: list[str] = []


def _fail_the_first_time(channel: Channel, queue: str) -> int:
    if queue == BOARD_QUEUE and not _failed:
        _failed.append(queue)
        raise BrokerConnectionError("the queue length cannot be read")
    return _read_length(channel, queue)


pytest.MonkeyPatch().setattr(Channel, "_size", _fail_the_first_time)
