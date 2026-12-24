import asyncio
import os
import sys

import pytest


@pytest.mark.parametrize(
    ("password", "status"), [("a-real-app-password", 0), ("change-me-app-password", 1)]
)
async def test_the_settings_check_fails_on_an_unusable_value(password: str, status: int) -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "job_agent.startup",
        env=os.environ | {"APP_PASSWORD": password},
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(20):
        _, errors = await process.communicate()

    assert process.returncode == status
    assert ("APP_PASSWORD" in errors.decode()) is bool(status)
    assert password not in errors.decode()
