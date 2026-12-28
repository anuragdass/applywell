"""Reads the emails about an account as the person who gets them."""

import email
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from email.message import EmailMessage
from email.policy import default

from applywell.clients.mail import MailClient
from applywell.config import Settings
from applywell.db.account_emails import due_account_emails
from applywell.db.connection import Database
from applywell.schemas.mail import Mailbox
from applywell.services.account_emails import send_account_email
from tests.smtp_server import HOST, MailServer, serve

LINK = re.compile(r"https?://\S+\?link=([\w-]+)")


class Mailroom:
    def __init__(self, server: MailServer, database: Database, settings: Settings) -> None:
        self.server = server
        self.database = database
        self.settings = settings.model_copy(
            update={
                "smtp_host": HOST,
                "smtp_port": server.port,
                "smtp_from": Mailbox(address="jobs@example.com"),
                "smtp_security": "none",
                "smtp_username": None,
                "smtp_timeout_seconds": 5,
            }
        )

    async def deliver(self) -> list[EmailMessage]:
        """Sends what is due, as the worker does, and gives what arrived by it."""
        before = len(self.server.received)
        async with self.database.unit_of_work() as session:
            due = await due_account_emails(session, 100)
        mail = MailClient(self.settings)
        for email_id in due:
            await send_account_email(
                email_id, mail=mail, database=self.database, settings=self.settings
            )
        return [
            email.message_from_bytes(received.content, EmailMessage, policy=default)
            for received in self.server.received[before:]
        ]

    async def deliver_one(self) -> EmailMessage:
        [arrived] = await self.deliver()
        return arrived


def words(message: EmailMessage) -> str:
    return str(message.get_content())


def link_token(message: EmailMessage) -> str:
    found = LINK.search(words(message))
    assert found
    return found[1]


@asynccontextmanager
async def open_mailroom(
    database: Database, settings: Settings, server: MailServer | None = None
) -> AsyncGenerator[Mailroom]:
    async with serve(server or MailServer(), "none") as running:
        yield Mailroom(running, database, settings)
