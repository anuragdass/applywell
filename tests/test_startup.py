import asyncio
import os
import sys

import pytest


async def run_preflight(environment: dict[str, str]) -> tuple[int | None, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.startup",
        env=os.environ | environment,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(20):
        _, errors = await process.communicate()
    return process.returncode, errors.decode()


@pytest.mark.parametrize(
    ("password", "status"), [("a-real-database-password", 0), ("change-me-database-password", 1)]
)
async def test_the_settings_check_fails_on_an_unusable_value(password: str, status: int) -> None:
    returncode, errors = await run_preflight({"POSTGRES_PASSWORD": password})

    assert returncode == status
    assert ("POSTGRES_PASSWORD" in errors) is bool(status)
    assert password not in errors


@pytest.mark.parametrize(("debug", "mode"), [("true", "local mode"), ("false", "production mode")])
async def test_the_settings_check_says_which_mode_runs(debug: str, mode: str) -> None:
    password = "a-real-database-password"
    returncode, errors = await run_preflight(
        {
            "DEBUG": debug,
            "ALLOWED_HOSTS": "localhost",
            "PUBLIC_URL": "https://localhost",
            "SMTP_HOST": "smtp.example.com",
            "SMTP_FROM": "jobs@example.com",
            "ENCRYPTION_KEYS": "an-encryption-key-for-production-tests",
            "POSTGRES_PASSWORD": password,
            "LOG_LEVEL": "INFO",
        }
    )

    assert returncode == 0
    assert errors.count("Running in ") == 1
    assert mode in errors
    assert password not in errors


async def test_a_left_over_shared_password_does_not_stop_the_start() -> None:
    returncode, errors = await run_preflight({"APP_PASSWORD": "short"})

    assert returncode == 0
    assert "APP_PASSWORD" not in errors
