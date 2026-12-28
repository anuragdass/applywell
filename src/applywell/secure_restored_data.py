import asyncio
import sys

from applywell.config import Settings
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.db.restored_data import secure_restored_data
from applywell.startup import settings_or_exit

APPLICATION_NAME = "applywell-secure-restored-data"


async def secure(settings: Settings) -> None:
    database = Database(settings, APPLICATION_NAME, pool_size=1, max_overflow=0)
    try:
        async with database.unit_of_work() as session:
            await secure_restored_data(session)
    finally:
        await database.dispose()


def main() -> None:
    settings = settings_or_exit()
    try:
        asyncio.run(secure(settings))
    except DATABASE_UNAVAILABLE as error:
        sys.exit(f"The database did not answer ({type(error).__name__}). Is it running?")


if __name__ == "__main__":
    main()
