import logging
import socket

import uvicorn

from applywell.config import Settings
from applywell.web.access_log import private_access_filter
from applywell.web.app import create_app
from applywell.web.context import build_context


class LiveAwareServer(uvicorn.Server):
    def __init__(self, settings: Settings, host: str, port: int) -> None:
        self.context = build_context(settings)
        self.listener_failed = False
        super().__init__(
            uvicorn.Config(
                create_app(self.context, self._stop_after_listener_failure),
                host=host,
                port=port,
                log_config=None,
                server_header=False,
                proxy_headers=bool(settings.trusted_proxies),
                forwarded_allow_ips=[str(network) for network in settings.trusted_proxies],
                ws="none",
                timeout_graceful_shutdown=settings.shutdown_timeout_seconds,
            )
        )
        logging.getLogger("uvicorn.access").addFilter(private_access_filter)

    def _stop_after_listener_failure(self) -> None:
        self.listener_failed = True
        self.should_exit = True

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # Uvicorn waits for open responses before the lifespan ends, so streams close here.
        self.context.broker.close()
        await super().shutdown(sockets)
