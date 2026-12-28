import asyncio
import os
import sys

from pydantic import SecretStr

from applywell.db.connection import Database
from applywell.services.account_links import AccountLinks
from applywell.services.accounts import AccountService
from tests.account_steps import EMAIL, LIFETIME, OTHER_PASSWORD, credentials


async def run(*arguments: str, **environment: str) -> tuple[int | None, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.new_password_link",
        *arguments,
        env=os.environ | environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(30):
        printed, errors = await process.communicate()
    return process.returncode, printed.decode(), errors.decode()


async def test_the_printed_link_chooses_a_new_password(database: Database) -> None:
    accounts = AccountService(database, LIFETIME, open_sign_up=True)
    await accounts.register(credentials())

    status, printed, said = await run("Person@Example.com", PUBLIC_URL="http://localhost:9090")

    address, _, token = printed.strip().partition("?link=")
    assert (status, address) == (0, "http://localhost:9090/reset-password")
    assert "It works once, for 60 minutes." in said
    await AccountLinks(database, accounts).reset_password(
        SecretStr(token), SecretStr(OTHER_PASSWORD)
    )
    assert await accounts.authenticate(credentials(password=OTHER_PASSWORD))


async def test_what_cannot_work_is_said_plainly(database: Database) -> None:
    unknown = await run(EMAIL)
    missing = await run()
    empty = await run(" ")
    unreachable = await run(EMAIL, POSTGRES_PORT="1")

    for (status, printed, said), words in (
        (unknown, "No account has this email address."),
        (missing, "Give the email address"),
        (empty, "That is not a valid email address."),
        (unreachable, "The database did not answer"),
    ):
        assert (status, printed) == (1, "")
        assert words in said
        assert "Traceback" not in said
