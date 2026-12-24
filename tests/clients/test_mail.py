import asyncio
import email
import logging
import socket
import traceback
from email.message import EmailMessage
from email.policy import default
from email.utils import parsedate_to_datetime

import pytest
import trustme

from applywell.clients.mail import (
    MailClient,
    MailError,
    MailNotConfiguredError,
    MailRejectedError,
    MailTemporaryError,
)
from applywell.config import Settings
from applywell.schemas.mail import OutgoingMessage, SmtpSecurity
from tests.clients.conftest import Configure
from tests.smtp_server import (
    HOST,
    PASSWORD,
    USERNAME,
    MailServer,
    serve,
    serve_raw,
    server_tls_context,
)

RECIPIENT = "private.person@example.com"
SUBJECT = "Confidential subject"
BODY = "Confidential body"
MESSAGE = OutgoingMessage(recipient=RECIPIENT, subject=SUBJECT, text=BODY)
SENDER = "Applywell <jobs@example.com>"
SECURITIES: tuple[SmtpSecurity, ...] = ("starttls", "tls", "none")


def settings_for(
    configure: Configure, port: int, security: SmtpSecurity = "starttls", **variables: object
) -> Settings:
    return configure(
        **{
            "host": HOST,
            "port": port,
            "security": security,
            "from": SENDER,
            "username": USERNAME,
            "password": PASSWORD,
            "timeout_seconds": 5,
        }
        | variables
    )


async def failure_of(settings: Settings, message: OutgoingMessage = MESSAGE) -> MailError:
    with pytest.raises(MailError) as raised:
        async with asyncio.timeout(20):
            await MailClient(settings).send(message)
    shown = "".join(traceback.format_exception(raised.value)) + repr(raised.value)
    for secret in (PASSWORD, message.recipient, message.subject, message.text):
        assert secret not in shown
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    return raised.value


def parse(content: bytes) -> EmailMessage:
    parsed = email.message_from_bytes(content, policy=default)
    assert isinstance(parsed, EmailMessage)
    return parsed


@pytest.mark.parametrize("security", SECURITIES)
async def test_a_message_is_delivered_correctly_encoded(
    configure: Configure, authority: trustme.CA, security: SmtpSecurity
) -> None:
    message = OutgoingMessage(
        recipient=RECIPIENT,
        subject="Überprüfung ✓ " * 10,
        text="Grüße\n.\nA line that is only a dot came before this one.\n" + "x" * 2000,
        html="<p>Grüße</p>",
    )
    async with serve(MailServer(), security, server_tls_context(authority)) as server:
        settings = settings_for(
            configure, server.port, security, **{"from": "Büro Applywell <jobs@example.com>"}
        )
        await MailClient(settings).send(message)

    [received] = server.received
    assert received.encrypted is (security != "none")
    assert received.sender == "jobs@example.com"
    assert received.recipients == [RECIPIENT]
    assert received.greeting == "example.com"
    assert server.logins == [(USERNAME, PASSWORD)]
    assert max(map(len, received.content.split(b"\r\n"))) <= 998
    parsed = parse(received.content)
    assert parsed["From"] == "Büro Applywell <jobs@example.com>"
    assert parsed["To"] == RECIPIENT
    assert parsed["Subject"] == message.subject
    assert parsedate_to_datetime(str(parsed["Date"])).tzinfo is not None
    assert str(parsed["Message-ID"]).endswith("@example.com>")
    assert socket.gethostname().encode() not in received.content
    plain = parsed.get_body(("plain",))
    html = parsed.get_body(("html",))
    assert plain is not None
    assert html is not None
    assert plain.get_content().splitlines() == message.text.splitlines()
    assert html.get_content().strip() == "<p>Grüße</p>"
    await asyncio.wait_for(server.disconnected.wait(), 5)


async def test_an_international_address_is_sent_to_a_server_that_supports_it(
    configure: Configure,
) -> None:
    message = OutgoingMessage(recipient="josé@example.com", subject=SUBJECT, text=BODY)
    async with serve(MailServer(), "none") as server:
        settings = settings_for(configure, server.port, "none")
        await MailClient(settings).send(message)

    assert server.received[0].recipients == ["josé@example.com"]


async def test_an_international_address_the_server_cannot_take_is_refused(
    configure: Configure,
) -> None:
    message = OutgoingMessage(recipient="josé@example.com", subject=SUBJECT, text=BODY)
    async with serve(MailServer(smtputf8=False), "none") as server:
        error = await failure_of(settings_for(configure, server.port, "none"), message)

    assert isinstance(error, MailRejectedError)
    assert "international characters" in str(error)
    assert not server.received


async def test_without_a_username_no_sign_in_is_attempted(configure: Configure) -> None:
    async with serve(MailServer(), "none") as server:
        settings = configure(
            host=HOST, port=server.port, security="none", **{"from": "jobs@example.com"}
        )
        await MailClient(settings).send(MESSAGE)

    assert len(server.received) == 1
    assert not server.logins


async def test_unconfigured_email_is_its_own_error(configure: Configure) -> None:
    error = await failure_of(configure())

    assert isinstance(error, MailNotConfiguredError)
    assert "SMTP_HOST" in str(error)


async def test_a_server_without_starttls_gets_no_credentials_and_no_message(
    configure: Configure,
) -> None:
    async with serve(MailServer(), "none") as server:
        error = await failure_of(settings_for(configure, server.port, "starttls"))

    assert isinstance(error, MailRejectedError)
    assert "STARTTLS" in str(error)
    assert not server.logins
    assert not server.received
    await asyncio.wait_for(server.disconnected.wait(), 5)


@pytest.mark.parametrize("security", ["starttls", "tls"])
@pytest.mark.parametrize("problem", ["unknown authority", "wrong name"])
async def test_an_untrusted_certificate_is_refused(
    configure: Configure, authority: trustme.CA, security: SmtpSecurity, problem: str
) -> None:
    tls = (
        server_tls_context(trustme.CA())
        if problem == "unknown authority"
        else server_tls_context(authority, "other.example.com")
    )
    async with serve(MailServer(), security, tls) as server:
        error = await failure_of(settings_for(configure, server.port, security))

    assert isinstance(error, MailRejectedError)
    assert "certificate" in str(error)
    assert not server.logins
    assert not server.received


async def test_implicit_tls_to_a_plain_port_names_the_settings(configure: Configure) -> None:
    async with serve(MailServer(), "none") as server:
        error = await failure_of(settings_for(configure, server.port, "tls"))

    assert isinstance(error, MailRejectedError)
    assert "SMTP_SECURITY" in str(error)


@pytest.mark.parametrize("password", ["wrong-password", "wröng"])
async def test_bad_credentials_are_a_permanent_refusal(
    configure: Configure, authority: trustme.CA, password: str
) -> None:
    async with serve(MailServer(), "starttls", server_tls_context(authority)) as server:
        error = await failure_of(settings_for(configure, server.port, password=password))

    assert isinstance(error, MailRejectedError)
    assert "SMTP_PASSWORD" in str(error)
    assert password not in str(error)
    assert not server.received


async def test_a_server_that_offers_no_sign_in_is_a_permanent_refusal(
    configure: Configure,
) -> None:
    async with serve(MailServer(offers_sign_in=False), "none") as server:
        error = await failure_of(settings_for(configure, server.port, "none"))
        await asyncio.wait_for(server.disconnected.wait(), 5)

    assert isinstance(error, MailRejectedError)
    assert "no way to sign in" in str(error)
    assert not server.received


SIGN_IN_WANTED = "wants a sign-in or an encrypted connection first; check SMTP_USERNAME"
REFUSED_SENDER = "refused the sender; check SMTP_FROM"
REFUSED_RECIPIENT = "refused the recipient address; check the address, or SMTP_USERNAME"
REFUSED_MESSAGE = "refused the message; check that SMTP_FROM"


@pytest.mark.parametrize(
    ("stage", "reply", "kind", "advice"),
    [
        ("MAIL", "451 4.3.0 try later", MailTemporaryError, REFUSED_SENDER),
        ("MAIL", "553 5.1.0 not yours", MailRejectedError, REFUSED_SENDER),
        ("MAIL", "530 5.7.0 Authentication required", MailRejectedError, SIGN_IN_WANTED),
        ("RCPT", "450 4.2.1 {address} is busy", MailTemporaryError, REFUSED_RECIPIENT),
        ("RCPT", "550 5.1.1 {address} does not exist", MailRejectedError, REFUSED_RECIPIENT),
        ("RCPT", "530 5.7.0 {address} sign in first", MailRejectedError, SIGN_IN_WANTED),
        ("DATA", "421 4.7.0 {address} come back later", MailTemporaryError, REFUSED_MESSAGE),
        ("DATA", "452 4.2.2 {address} mailbox full", MailTemporaryError, REFUSED_MESSAGE),
        (
            "DATA",
            "554 5.7.1 " + SUBJECT + " looks like spam to {address}",
            MailRejectedError,
            REFUSED_MESSAGE,
        ),
        ("DATA", "530 5.7.0 Authentication required", MailRejectedError, SIGN_IN_WANTED),
    ],
)
async def test_a_refusal_names_what_to_check_and_is_never_quoted(
    configure: Configure, stage: str, reply: str, kind: type[MailError], advice: str
) -> None:
    async with serve(MailServer(replies={stage: reply}), "none") as server:
        settings = configure(
            host=HOST, port=server.port, security="none", **{"from": "jobs@example.com"}
        )
        error = await failure_of(settings)
        await asyncio.wait_for(server.disconnected.wait(), 5)

    assert type(error) is kind
    assert advice in str(error)
    assert f"(reply {reply[:3]})" in str(error)
    assert not server.received


@pytest.mark.parametrize(
    ("greeting", "kind"),
    [
        (b"421 too busy\r\n", MailTemporaryError),
        (b"554 go away\r\n", MailRejectedError),
        (b"HTTP/1.1 400 Bad Request\r\n", MailTemporaryError),
    ],
)
async def test_a_refusing_greeting_is_classified(
    configure: Configure, greeting: bytes, kind: type[MailError]
) -> None:
    async with serve_raw(greeting) as (port, hung_up):
        error = await failure_of(settings_for(configure, port, "none"))
        await asyncio.wait_for(hung_up.wait(), 5)

    assert type(error) is kind


@pytest.mark.parametrize("security", SECURITIES)
async def test_a_silent_server_times_out_and_is_hung_up_on(
    configure: Configure, security: SmtpSecurity
) -> None:
    async with serve_raw() as (port, hung_up):
        error = await failure_of(settings_for(configure, port, security, timeout_seconds=0.5))
        await asyncio.wait_for(hung_up.wait(), 5)

    assert isinstance(error, MailTemporaryError)
    assert "in time" in str(error)


async def test_the_timeout_covers_the_whole_send(configure: Configure) -> None:
    loop = asyncio.get_running_loop()
    async with serve(MailServer(silent_on="DATA"), "none") as server:
        settings = settings_for(configure, server.port, "none", timeout_seconds=1)
        started = loop.time()
        error = await failure_of(settings)
        await asyncio.wait_for(server.disconnected.wait(), 5)

    assert isinstance(error, MailTemporaryError)
    assert loop.time() - started < 3


@pytest.mark.parametrize(
    ("silent_on", "delayed_commands_fit", "sent"), [(None, False, False), ("QUIT", True, True)]
)
async def test_one_deadline_covers_commands_that_each_answer_in_time(
    configure: Configure, silent_on: str | None, delayed_commands_fit: bool, sent: bool
) -> None:
    loop = asyncio.get_running_loop()
    # MAIL, RCPT and DATA each answer well inside the timeout.
    mail_server = MailServer(reply_delay=0.3 if delayed_commands_fit else 0.5, silent_on=silent_on)
    async with serve(mail_server, "none") as server:
        settings = settings_for(configure, server.port, "none", timeout_seconds=1.2)
        started = loop.time()
        if sent:
            await MailClient(settings).send(MESSAGE)
        else:
            assert isinstance(await failure_of(settings), MailTemporaryError)
        elapsed = loop.time() - started

    assert elapsed < 1.8
    assert len(server.received) == int(sent)


async def test_plaintext_injected_after_the_starttls_reply_is_ignored(
    configure: Configure, authority: trustme.CA
) -> None:
    mail_server = MailServer(injected_after_starttls="554 injected by someone in between")
    async with serve(mail_server, "starttls", server_tls_context(authority)) as server:
        await MailClient(settings_for(configure, server.port)).send(MESSAGE)

    assert server.received[0].encrypted
    assert server.logins == [(USERNAME, PASSWORD)]


@pytest.mark.parametrize("cancel", [False, True], ids=["timeout", "cancelled"])
async def test_a_frozen_tls_server_is_hung_up_on_at_once(
    configure: Configure, authority: trustme.CA, cancel: bool
) -> None:
    async with serve_raw(tls=server_tls_context(authority)) as (port, hung_up):
        settings = settings_for(configure, port, "tls", timeout_seconds=30 if cancel else 1)
        sending = asyncio.create_task(MailClient(settings).send(MESSAGE))
        if cancel:
            await asyncio.sleep(1)
            sending.cancel()

        with pytest.raises(asyncio.CancelledError if cancel else MailTemporaryError):
            await sending
        await asyncio.wait_for(hung_up.wait(), 3)


async def test_an_unreachable_server_is_a_temporary_failure(configure: Configure) -> None:
    with socket.socket() as unused:
        unused.bind((HOST, 0))
        error = await failure_of(settings_for(configure, unused.getsockname()[1], "none"))

    assert isinstance(error, MailTemporaryError)
    assert "SMTP_HOST" in str(error)


@pytest.mark.parametrize("silent_on", [None, "DATA"])
async def test_cancelling_a_send_closes_the_connection(
    configure: Configure, silent_on: str | None
) -> None:
    mail_server = MailServer(silent_on=silent_on or "DATA")
    async with serve(mail_server, "none") as server:
        sending = asyncio.create_task(
            MailClient(settings_for(configure, server.port, "none")).send(MESSAGE)
        )
        reached = server.stalled if silent_on else server.connected
        await asyncio.wait_for(reached.wait(), 5)
        sending.cancel()

        with pytest.raises(asyncio.CancelledError):
            await sending
        await asyncio.wait_for(server.disconnected.wait(), 5)


@pytest.mark.parametrize(
    "mail_server",
    [
        MailServer(drop_on_quit=True),
        MailServer(silent_on="QUIT"),
        MailServer(replies={"QUIT": "421 closing badly"}),
    ],
    ids=["dropped", "silent", "refused"],
)
async def test_a_failed_quit_after_acceptance_counts_as_sent(
    configure: Configure, mail_server: MailServer
) -> None:
    async with serve(mail_server, "none") as server:
        settings = settings_for(configure, server.port, "none", timeout_seconds=1)
        async with asyncio.timeout(5):
            await MailClient(settings).send(MESSAGE)
        await asyncio.wait_for(server.disconnected.wait(), 5)

    assert len(server.received) == 1


@pytest.mark.parametrize("reply", [None, "550 5.1.1 {address} does not exist"])
async def test_nothing_private_is_logged_at_debug(
    configure: Configure,
    authority: trustme.CA,
    caplog: pytest.LogCaptureFixture,
    reply: str | None,
) -> None:
    caplog.set_level(logging.DEBUG)
    replies = {"RCPT": reply} if reply else {}
    async with serve(
        MailServer(replies=replies), "starttls", server_tls_context(authority)
    ) as server:
        client = MailClient(settings_for(configure, server.port))
        if reply:
            with pytest.raises(MailRejectedError):
                await client.send(MESSAGE)
        else:
            await client.send(MESSAGE)

    # "mail.log" is the fake server's own logger, not the application's.
    logged = "".join(record.getMessage() for record in caplog.records if record.name != "mail.log")
    for secret in (PASSWORD, RECIPIENT, SUBJECT, BODY):
        assert secret not in logged
