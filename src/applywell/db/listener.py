import asyncio
import logging
from collections.abc import Sequence
from typing import Protocol

import psycopg
from psycopg import sql

from applywell.config import Settings
from applywell.db.connection import DATABASE_UNAVAILABLE

logger = logging.getLogger(__name__)


class NotificationHandler(Protocol):
    async def on_connect(self) -> None: ...

    async def on_notification(self, channel: str) -> None: ...

    def on_disconnect(self) -> None: ...


class Listener:
    def __init__(
        self,
        settings: Settings,
        application_name: str,
        channels: Sequence[str],
        handler: NotificationHandler,
    ) -> None:
        self._settings = settings
        self._application_name = application_name
        self._channels = channels
        self._handler = handler
        self.connected = asyncio.Event()

    async def run(self) -> None:
        delay = self._settings.listener_backoff_initial_seconds
        while True:
            try:
                async with await self._connect() as connection:
                    for channel in self._channels:
                        await connection.execute(
                            sql.SQL("LISTEN {}").format(sql.Identifier(channel))
                        )
                    await self._handler.on_connect()
                    self.connected.set()
                    delay = self._settings.listener_backoff_initial_seconds
                    async for notification in connection.notifies():
                        await self._handler.on_notification(notification.channel)
            except DATABASE_UNAVAILABLE as error:
                logger.warning(
                    "Lost the database listener (%s), retrying in %.1fs",
                    type(error).__name__,
                    delay,
                )
            finally:
                self.connected.clear()
                self._handler.on_disconnect()
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._settings.listener_backoff_max_seconds)

    async def _connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(
            host=self._settings.postgres_host,
            port=self._settings.postgres_port,
            user=self._settings.postgres_user,
            password=self._settings.postgres_password.get_secret_value(),
            dbname=self._settings.postgres_db,
            connect_timeout=self._settings.db_connect_timeout_seconds,
            application_name=self._application_name,
            keepalives=1,
            keepalives_idle=self._settings.listener_keepalive_idle_seconds,
            keepalives_interval=self._settings.listener_keepalive_interval_seconds,
            keepalives_count=self._settings.listener_keepalive_count,
            autocommit=True,
        )
