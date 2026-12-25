import asyncio

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from applywell.db import models
from applywell.db.connection import database_url
from applywell.db.error_privacy import withhold_data_from_errors
from applywell.startup import settings_or_exit


def run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=models.AgentStateRecord.metadata,
        compare_type=True,
        compare_server_default=True,
        autogenerate_plugins=["alembic.autogenerate.*", "alembic.ext.checkconstraint_byname"],
    )
    with context.begin_transaction():
        context.run_migrations()


async def migrate() -> None:
    settings = settings_or_exit()
    engine = create_async_engine(
        database_url(settings),
        poolclass=pool.NullPool,
        hide_parameters=True,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_seconds,
            "options": f"-c lock_timeout={int(settings.db_migration_lock_timeout_seconds * 1000)}",
        },
    )
    withhold_data_from_errors(engine.sync_engine)
    async with engine.connect() as connection:
        await connection.run_sync(run_migrations)
    await engine.dispose()


asyncio.run(migrate())
