import sys
from http import HTTPStatus
from http.client import HTTPConnection

from job_agent.startup import settings_or_exit
from job_agent.web import CONTAINER_PORT

TIMEOUT_SECONDS = 5


def main() -> None:
    settings = settings_or_exit()
    connection = HTTPConnection("127.0.0.1", CONTAINER_PORT, timeout=TIMEOUT_SECONDS)
    try:
        connection.request("GET", "/healthz", headers={"Host": settings.allowed_hosts[0]})
        status = connection.getresponse().status
    finally:
        connection.close()
    sys.exit(0 if status == HTTPStatus.OK else 1)


if __name__ == "__main__":
    main()
