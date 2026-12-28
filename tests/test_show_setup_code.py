import asyncio
import os
import sys

from applywell.config import Settings
from applywell.services.setup_code import setup_code

PRODUCTION = {
    "DEBUG": "false",
    "ALLOWED_HOSTS": "applywell.example.com",
    "PUBLIC_URL": "https://applywell.example.com",
    "SMTP_HOST": "smtp.example.com",
    "SMTP_FROM": "jobs@example.com",
    "ENCRYPTION_KEYS": "an-encryption-key-for-production-tests",
}


async def run(**environment: str) -> tuple[int | None, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.show_setup_code",
        env=os.environ | environment,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(30):
        printed, errors = await process.communicate()
    return process.returncode, printed.decode(), errors.decode()


async def test_the_code_is_printed_only_where_it_is_asked_for(settings: Settings) -> None:
    production = await run(**PRODUCTION)
    local = await run()
    open_to_all = await run(**PRODUCTION, SIGN_UP="open")

    assert production[:2] == (0, f"{setup_code(settings.secret_key)}\n")
    for status, printed, said in (local, open_to_all):
        assert (status, printed) == (1, "")
        assert "No setup code is needed" in said
