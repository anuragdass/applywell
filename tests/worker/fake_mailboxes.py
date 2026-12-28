"""Workers whose mail servers take every email, and write down to whom it went."""

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from applywell.clients.personal_mail import MailOutcome, PersonalMail
from applywell.schemas.connected_mailbox import MailboxSignIn
from applywell.schemas.mail import OutgoingMessage


def _write_down(line: str) -> None:
    with Path(os.environ["SENT_EMAILS"]).open("a") as sent:
        sent.write(line)


async def _take(
    _: PersonalMail,
    mailbox: MailboxSignIn,
    sender_name: str,
    message: OutgoingMessage,
    begin: Callable[[], Awaitable[bool]],
    *,
    timeout_seconds: float,
) -> MailOutcome:
    if not await begin():
        return "not_begun"
    _write_down(f"{mailbox.address} {message.recipient}\n")
    if "breaks" in message.text:
        raise KeyError("private words")
    return "sent"


pytest.MonkeyPatch().setattr(PersonalMail, "send", _take)
