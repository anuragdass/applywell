from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import psycopg
from sqlalchemy import URL, exc, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from applywell.config import Settings
from applywell.db.error_privacy import withhold_data_from_errors

DATABASE_UNAVAILABLE: tuple[type[Exception], ...] = (
    psycopg.OperationalError,
    exc.OperationalError,
    exc.InterfaceError,
    exc.TimeoutError,
)


def database_url(settings: Settings) -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database=settings.postgres_db,
    )


class Database:
    def __init__(
        self, settings: Settings, application_name: str, pool_size: int, max_overflow: int
    ) -> None:
        statement_timeout_ms = int(settings.db_statement_timeout_seconds * 1000)
        self.engine = create_async_engine(
            database_url(settings),
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_timeout=settings.db_pool_timeout_seconds,
            pool_pre_ping=True,
            hide_parameters=True,
            connect_args={
                "connect_timeout": settings.db_connect_timeout_seconds,
                "application_name": application_name,
                "options": (
                    f"-c statement_timeout={statement_timeout_ms} "
                    f"-c idle_in_transaction_session_timeout={statement_timeout_ms}"
                ),
            },
        )
        withhold_data_from_errors(self.engine.sync_engine)
        self._sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    @asynccontextmanager
    async def unit_of_work(self) -> AsyncGenerator[AsyncSession]:
        async with self._sessions() as session, session.begin():
            yield session

    @asynccontextmanager
    async def consistent_reads(self) -> AsyncGenerator[AsyncSession]:
        async with self.unit_of_work() as session:
            # Otherwise each statement sees what was committed just before it.
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
            yield session

    async def ping(self) -> None:
        async with self.unit_of_work() as session:
            await session.execute(text("SELECT 1"))

    async def dispose(self) -> None:
        await self.engine.dispose()
