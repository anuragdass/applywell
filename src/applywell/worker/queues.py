from celery import Celery
from pydantic import NonNegativeInt, TypeAdapter

SLOW_QUEUE = "slow"
_MESSAGE_COUNT: TypeAdapter[int] = TypeAdapter(NonNegativeInt)


def waiting_messages(app: Celery, queue: str) -> int:
    # Messages a worker has taken and not yet acknowledged are not counted.
    with app.connection_or_acquire() as connection:
        declared = connection.default_channel.queue_declare(queue=queue)
        return _MESSAGE_COUNT.validate_python(declared.message_count)
