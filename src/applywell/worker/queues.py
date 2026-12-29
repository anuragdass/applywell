from celery import Celery
from pydantic import NonNegativeInt, TypeAdapter

# Served by a worker of its own: a large job board takes minutes, and nobody waits for it.
BOARD_QUEUE = "boards"
# Each kind of work that people wait for has its own, since a worker takes turns between them.
RESUME_QUEUE = "resumes"
POSTING_QUEUE = "postings"
APPLICATION_QUEUE = "applications"
# Served by a worker of its own, the only one that can open the browser.
BROWSER_QUEUE = "browser"
# Named here, because their module needs the browser client, which only that worker has.
CHECK_BROWSER_TASK = "applywell.check_browser"
SEND_APPLICATION_TASK = "applywell.send_application"
_MESSAGE_COUNT: TypeAdapter[int] = TypeAdapter(NonNegativeInt)


def waiting_messages(app: Celery, queue: str) -> int:
    # Messages a worker has taken and not yet acknowledged are not counted.
    with app.connection_or_acquire() as connection:
        declared = connection.default_channel.queue_declare(queue=queue)
        return _MESSAGE_COUNT.validate_python(declared.message_count)
