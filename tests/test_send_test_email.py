import asyncio
import os
import sys
from pathlib import Path

import pytest
import trustme

from tests.smtp_server import HOST, PASSWORD, USERNAME, MailServer, serve, server_tls_context, trust

RECIPIENT = "private.person@example.com"


async def run_command(*arguments: str) -> tuple[int | None, str, str]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "applywell.send_test_email",
        *arguments,
        env=os.environ | {"LOG_LEVEL": "DEBUG"},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with asyncio.timeout(30):
        output, errors = await process.communicate()
    return process.returncode, output.decode(), errors.decode()


@pytest.fixture(autouse=True)
def mail_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [name for name in os.environ if name.startswith("SMTP_")]:
        monkeypatch.delenv(name)


def configure(monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    for name, value in {
        "SMTP_HOST": HOST,
        "SMTP_PORT": str(port),
        "SMTP_USERNAME": USERNAME,
        "SMTP_PASSWORD": PASSWORD,
        "SMTP_FROM": "Applywell <jobs@example.com>",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("reply", [None, "550 5.1.1 {address} does not exist"])
async def test_the_command_says_in_one_sentence_what_happened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reply: str | None
) -> None:
    authority = trustme.CA()
    trust(authority, tmp_path, monkeypatch)
    mail_server = MailServer(replies={"RCPT": reply} if reply else {})
    async with serve(mail_server, "starttls", server_tls_context(authority)) as server:
        configure(monkeypatch, server.port)
        status, output, errors = await run_command(RECIPIENT)

    assert status == (1 if reply else 0)
    assert len(server.received) == (0 if reply else 1)
    if reply:
        assert "The test email was not sent: the mail server refused the recipient" in errors
        assert not output
    else:
        assert output.startswith("The mail server accepted the test email")
        assert output.count("\n") == 1
    for secret in (PASSWORD, RECIPIENT, "Traceback"):
        assert secret not in output + errors


@pytest.mark.parametrize(
    ("arguments", "sentence"),
    [
        ((), "Give one email address"),
        (("a@example.com", "b@example.com"), "Give one email address"),
        (("a@example.com\nBcc: b@example.com",), "not a valid email address"),
        (("me@home.local",), "needs a public domain, not localhost or .local"),
        ((RECIPIENT,), "set SMTP_HOST and SMTP_FROM"),
    ],
)
async def test_the_command_fails_plainly(arguments: tuple[str, ...], sentence: str) -> None:
    status, output, errors = await run_command(*arguments)

    assert status == 1
    assert not output
    assert sentence in errors
    assert "Traceback" not in errors
    assert RECIPIENT not in errors


async def test_the_command_names_a_missing_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMTP_HOST", HOST)

    status, _, errors = await run_command(RECIPIENT)

    assert status == 1
    assert "also set SMTP_FROM" in errors
