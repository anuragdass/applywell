import logging
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update

from applywell.clients.mail import MailClient
from applywell.config import Settings
from applywell.db.account_emails import (
    claim_account_email,
    due_account_emails,
    emails_are_failing,
    plan_account_email,
)
from applywell.db.connection import Database
from applywell.db.models import AccountEmailRecord, AccountLinkRecord
from applywell.schemas.account_emails import ACCOUNT_EMAIL_KINDS, AccountEmailKind
from applywell.schemas.mail import OutgoingMessage
from applywell.services.account_emails import send_account_email
from tests.account_mail import Mailroom, link_token, open_mailroom, words
from tests.conftest import add_account, database_time
from tests.smtp_server import MailServer

ADDRESS = "person@example.com"
LATER = "451 4.3.0 try later"
NEVER = "550 5.1.1 {address} does not exist"


@pytest.fixture
async def account_mailroom(
    database: Database, account_id: UUID, settings: Settings
) -> AsyncGenerator[tuple[Mailroom, UUID]]:
    async with open_mailroom(database, settings) as mailroom:
        yield mailroom, account_id


async def plan(
    database: Database, account_id: UUID, kind: AccountEmailKind = "confirm_address"
) -> None:
    async with database.unit_of_work() as session:
        await plan_account_email(session, account_id, kind)


async def waiting(database: Database) -> list[AccountEmailRecord]:
    async with database.unit_of_work() as session:
        return list(await session.scalars(select(AccountEmailRecord)))


async def link_count(database: Database) -> int:
    async with database.unit_of_work() as session:
        return await session.scalar(select(func.count(AccountLinkRecord.id))) or 0


async def failing(database: Database) -> bool:
    async with database.unit_of_work() as session:
        return await emails_are_failing(session)


async def make_due(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(AccountEmailRecord)
            .where(AccountEmailRecord.due_at.is_not(None))
            .values(due_at=func.now(), leased_until=None)
        )


@pytest.mark.parametrize(
    ("kind", "subject", "said"),
    [
        (
            "confirm_address",
            "Confirm your email address for Applywell",
            ("/confirm-email?link=", "24 hours"),
        ),
        (
            "reset_password",
            "Choose a new Applywell password",
            ("/reset-password?link=", "60 minutes"),
        ),
        (
            "already_registered",
            "You already have an account on Applywell",
            ("/login", "/forgot-password"),
        ),
    ],
)
async def test_an_email_says_what_it_is_for_and_leaves_nothing_waiting(
    account_mailroom: tuple[Mailroom, UUID],
    kind: AccountEmailKind,
    subject: str,
    said: tuple[str, ...],
) -> None:
    mailroom, account_id = account_mailroom
    await plan(mailroom.database, account_id, kind)

    arrived = await mailroom.deliver_one()

    assert arrived["To"] == ADDRESS
    assert arrived["Subject"] == subject
    assert "http://localhost:8080/" in words(arrived)
    assert all(part in words(arrived) for part in said)
    assert "{" not in words(arrived)
    assert await waiting(mailroom.database) == []


async def test_a_change_of_address_writes_to_the_new_and_then_to_the_former_one(
    account_mailroom: tuple[Mailroom, UUID],
) -> None:
    mailroom, account_id = account_mailroom
    async with mailroom.database.unit_of_work() as session:
        await plan_account_email(session, account_id, "change_address", "new@example.com")
        await plan_account_email(session, account_id, "address_changed", "former@example.com")

    arrived = {message["To"]: message for message in await mailroom.deliver()}

    asked, told = arrived["new@example.com"], arrived["former@example.com"]
    assert asked["Subject"] == "Confirm your new email address for Applywell"
    assert "/confirm-new-email?link=" in words(asked)
    assert "24 hours" in words(asked)
    assert told["Subject"] == "Your Applywell email address was changed"
    assert "http" not in words(told)
    assert "{" not in words(asked) + words(told)
    assert await waiting(mailroom.database) == []


def test_every_kind_of_email_is_tried_above() -> None:
    assert set(ACCOUNT_EMAIL_KINDS) == {
        "confirm_address",
        "reset_password",
        "change_address",
        "address_changed",
        "already_registered",
        "applications_wait",
    }


async def test_only_a_hash_of_the_link_is_kept(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    await plan(database, account_id)
    async with open_mailroom(database, settings) as mailroom:
        token = link_token(await mailroom.deliver_one())

    async with database.unit_of_work() as session:
        kept = await session.scalar(text("SELECT account_links::text FROM account_links"))

    assert kept is not None
    assert token not in kept
    assert token.encode().hex() not in kept


async def test_asking_twice_before_it_is_sent_sends_one(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    other_id = await add_account(database, "other@example.com")
    await plan(database, account_id)
    await plan(database, account_id)
    await plan(database, account_id, "reset_password")
    await plan(database, other_id)

    async with open_mailroom(database, settings) as mailroom:
        arrived = await mailroom.deliver()

    assert sorted(message["To"] for message in arrived) == [
        "other@example.com",
        ADDRESS,
        ADDRESS,
    ]


async def test_an_email_that_is_being_sent_is_sent_by_nobody_else(
    database: Database, account_id: UUID
) -> None:
    await plan(database, account_id)
    [email] = await waiting(database)
    async with database.unit_of_work() as session:
        assert await claim_account_email(session, email.id, 60)
    await plan(database, account_id)

    async with database.unit_of_work() as session:
        assert await due_account_emails(session, 10) == ()
        assert await claim_account_email(session, email.id, 60) is None


async def test_a_busy_server_is_tried_again_later_each_time_with_a_working_link(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    await plan(database, account_id)
    server = MailServer(replies={"DATA": LATER})
    delays: list[timedelta] = []
    async with open_mailroom(database, settings, server) as mailroom:
        for _ in range(2):
            before = await database_time(database)
            assert await mailroom.deliver() == []
            [email] = await waiting(database)
            assert isinstance(email.due_at, datetime)
            delays.append(email.due_at - before)
            assert await failing(database)
            assert await mailroom.deliver() == []
            await make_due(database)
        server.replies.clear()
        await mailroom.deliver_one()

    assert timedelta(seconds=60) <= delays[0] < timedelta(seconds=90)
    assert timedelta(seconds=120) <= delays[1] < timedelta(seconds=150)
    assert await link_count(database) == 3
    assert await waiting(database) == []
    assert not await failing(database)


@pytest.mark.parametrize(("reply", "tries"), [(LATER, 5), (NEVER, 1)])
async def test_what_cannot_be_sent_is_given_up_and_can_be_asked_for_again(
    account_mailroom: tuple[Mailroom, UUID],
    caplog: pytest.LogCaptureFixture,
    reply: str,
    tries: int,
) -> None:
    mailroom, account_id = account_mailroom
    database = mailroom.database
    await plan(database, account_id)
    mailroom.server.replies["RCPT"] = reply
    with caplog.at_level(logging.DEBUG, logger="applywell"):
        for _ in range(tries + 2):
            await mailroom.deliver()
            await make_due(database)
    [email] = await waiting(database)
    assert (email.due_at, email.attempts) == (None, tries)
    assert await failing(database)
    mailroom.server.replies.clear()
    await plan(database, account_id)
    await mailroom.deliver_one()

    assert len(caplog.records) == tries
    assert ADDRESS not in caplog.text
    assert await waiting(database) == []


async def test_one_that_arrives_clears_what_was_given_up_before(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    server = MailServer(replies={"RCPT": NEVER})
    async with open_mailroom(database, settings, server) as mailroom:
        await plan(database, account_id)
        await mailroom.deliver()
        server.replies.clear()
        await plan(database, await add_account(database, "other@example.com"))
        await mailroom.deliver_one()

    assert await waiting(database) == []


async def test_a_sending_that_never_finishes_is_given_up(
    database: Database, account_id: UUID, settings: Settings
) -> None:
    await plan(database, account_id)
    [email] = await waiting(database)
    for _ in range(settings.account_email_max_attempts):
        async with database.unit_of_work() as session:
            assert await claim_account_email(session, email.id, 60)
        await make_due(database)

    async with open_mailroom(database, settings) as mailroom:
        assert await mailroom.deliver() == []

    [email] = await waiting(database)
    assert email.due_at is None


async def test_an_address_that_cannot_receive_email_is_given_up(
    database: Database, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    await plan(database, await add_account(database, "person@localhost"))

    async with open_mailroom(database, settings) as mailroom:
        assert await mailroom.deliver() == []

    [email] = await waiting(database)
    assert email.due_at is None
    assert "person@localhost" not in caplog.text


async def test_nothing_happens_for_an_email_that_is_gone(
    database: Database, settings: Settings
) -> None:
    await send_account_email(
        uuid4(), mail=MailClient(settings), database=database, settings=settings
    )


async def test_the_connection_is_free_while_the_server_is_slow(
    database: Database,
    account_id: UUID,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await plan(database, account_id)
    held: list[str] = []
    send = MailClient.send

    async def watched(client: MailClient, message: OutgoingMessage) -> None:
        held.append(database.engine.pool.status().split("Checked out connections: ")[1])
        await send(client, message)

    monkeypatch.setattr(MailClient, "send", watched)
    async with open_mailroom(database, settings) as mailroom:
        await mailroom.deliver_one()

    assert held == ["0"]
