import sys

from job_agent.startup import settings_or_exit
from job_agent.web import CONTAINER_PORT
from job_agent.web.server import LiveAwareServer


def main() -> None:
    server = LiveAwareServer(settings_or_exit(), host="0.0.0.0", port=CONTAINER_PORT)  # noqa: S104
    server.run()
    if server.listener_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
