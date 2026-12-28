import asyncio
import sys

from pydantic import ValidationError

from applywell.config import Settings
from applywell.db.accounts import find_account
from applywell.db.connection import DATABASE_UNAVAILABLE, Database
from applywell.schemas.accounts import AccountEmail
from applywell.services.account_emails import new_link
from applywell.services.time_in_words import wait_in_words
from applywell.startup import settings_or_exit

APPLICATION_NAME = "applywell-new-password-link"


async def link_for(sought: AccountEmail, settings: Settings) -> str | None:
    database = Database(settings, APPLICATION_NAME, pool_size=1, max_overflow=0)
    try:
        async with database.unit_of_work() as session:
            account = await find_account(session, sought)
            if account is None:
                return None
            return await new_link(session, account.id, "reset_password", settings)
    finally:
        await database.dispose()


def main() -> None:
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit("Give the email address of the account that needs a new password.")
    settings = settings_or_exit()
    try:
        link = asyncio.run(link_for(AccountEmail(email=sys.argv[1]), settings))
    except ValidationError:
        sys.exit("That is not a valid email address.")
    except DATABASE_UNAVAILABLE as error:
        sys.exit(f"The database did not answer ({type(error).__name__}). Is it running?")
    if link is None:
        sys.exit("No account has this email address.")
    lifetime = wait_in_words(settings.reset_link_lifetime_seconds)
    sys.stderr.write(f"Open this link to choose a new password. It works once, for {lifetime}.\n")
    sys.stdout.write(f"{link}\n")


if __name__ == "__main__":
    main()
