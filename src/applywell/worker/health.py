import socket
import sys

from celery import Celery

from applywell.startup import settings_or_exit
from applywell.worker.broker import broker_transport_options, broker_url


def main() -> None:
    settings = settings_or_exit()
    node = f"{sys.argv[1]}@{socket.gethostname()}"
    app = Celery(broker=broker_url(settings), set_as_current=False)
    app.conf.update(
        broker_connection_timeout=settings.redis_timeout_seconds,
        broker_transport_options=broker_transport_options(settings),
    )
    replies = app.control.ping([node], timeout=settings.redis_timeout_seconds, limit=1)
    sys.exit(0 if replies else 1)


if __name__ == "__main__":
    main()
