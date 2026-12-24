import sys

from applywell.startup import settings_or_exit
from applywell.web import CONTAINER_PORT
from applywell.web.server import LiveAwareServer


def main() -> None:
    server = LiveAwareServer(settings_or_exit(), host="0.0.0.0", port=CONTAINER_PORT)  # noqa: S104
    server.run()
    if server.listener_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
