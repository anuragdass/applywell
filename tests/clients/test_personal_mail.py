import asyncio
import email
import email.policy
import socket
import traceback
from collections.abc import Callable
from pathlib import Path

import pytest
import trustme
import uvloop
from pydantic import SecretStr

from applywell.clients import personal_mail
from applywell.clients.personal_mail import MailboxSignInError, MailOutcome, PersonalMail
from applywell.clients.public_address import MayReach, connect_to
from applywell.schemas.connected_mailbox import (
    MailboxSignIn,
    MailPort,
    MailServer,
    SignInProblem,
)
from applywell.schemas.mail import Attachment, OutgoingMessage, SmtpSecurity
from tests.smtp_server import (
    HOST,
    PASSWORD,
    USERNAME,
    serve,
    serve_raw,
    server_tls_context,
    trust,
)
from tests.smtp_server import MailServer as ServerForTests

NAME = "mail.example.com"
WRONG_PASSWORD = "not the app password"
PORTS: list[tuple[MailPort, SmtpSecurity]] = [(465, "tls"), (587, "starttls")]

type LeadTo = Callable[[int], None]


@pytest.fixture(autouse=True)
def _trusted(authority: trustme.CA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    trust(authority, tmp_path, monkeypatch)


@pytest.fixture
def lead_to(monkeypatch: pytest.MonkeyPatch) -> LeadTo:
    """The well-known ports of the name lead to a server that a test has started."""

    def lead(port: int) -> None:
        async def connect(_: str, __: int, may_reach: MayReach) -> socket.socket:
            return await connect_to(HOST, port, may_reach)

        monkeypatch.setattr(personal_mail, "connect_to", connect)

    return lead


def mailbox(port: MailPort = 465, password: str = PASSWORD) -> MailboxSignIn:
    server = MailServer(host=NAME, port=port)
    return MailboxSignIn(address=USERNAME, server=server, app_password=SecretStr(password))


def mail(timeout_seconds: float = 5) -> PersonalMail:
    return PersonalMail(timeout_seconds, may_reach=lambda _: True)


async def problem_with(
    signing_in: MailboxSignIn, client: PersonalMail | None = None
) -> SignInProblem:
    with pytest.raises(MailboxSignInError) as raised:
        await (client or mail()).check_sign_in(signing_in)
    shown = "".join(traceback.format_exception(raised.value))
    for private in (signing_in.address, signing_in.app_password.get_secret_value()):
        assert private not in shown
    assert raised.value.__context__ is None
    return raised.value.problem


@pytest.mark.parametrize(("port", "security"), PORTS)
async def test_it_signs_in_and_sends_nothing(
    lead_to: LeadTo, authority: trustme.CA, port: MailPort, security: SmtpSecurity
) -> None:
    async with serve(ServerForTests(), security, server_tls_context(authority, NAME)) as server:
        lead_to(server.port)
        await mail().check_sign_in(mailbox(port))
        await asyncio.wait_for(server.disconnected.wait(), 5)

    assert server.logins == [(USERNAME, PASSWORD)]
    assert server.received == []


@pytest.mark.parametrize(("port", "security"), PORTS)
async def test_a_refused_password_is_told_apart(
    lead_to: LeadTo, authority: trustme.CA, port: MailPort, security: SmtpSecurity
) -> None:
    async with serve(ServerForTests(), security, server_tls_context(authority, NAME)) as server:
        lead_to(server.port)
        assert await problem_with(mailbox(port, WRONG_PASSWORD)) == "refused"
        await asyncio.wait_for(server.disconnected.wait(), 5)


@pytest.mark.parametrize(("port", "security"), PORTS)
async def test_a_server_that_cannot_prove_its_name_gets_no_password(
    lead_to: LeadTo, authority: trustme.CA, port: MailPort, security: SmtpSecurity
) -> None:
    for tls in (
        server_tls_context(authority, "other.example.com"),
        server_tls_context(trustme.CA(), NAME),
    ):
        async with serve(ServerForTests(), security, tls) as server:
            lead_to(server.port)
            assert await problem_with(mailbox(port)) == "not_secure"

        assert server.logins == []


async def test_a_server_without_encryption_gets_no_password(lead_to: LeadTo) -> None:
    async with serve(ServerForTests(), "none") as server:
        lead_to(server.port)
        assert await problem_with(mailbox(587)) == "not_secure"
        assert await problem_with(mailbox(465)) == "not_secure"

    assert server.logins == []


async def test_a_server_that_offers_no_sign_in_is_named(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    tls = server_tls_context(authority, NAME)
    async with serve(ServerForTests(offers_sign_in=False), "tls", tls) as server:
        lead_to(server.port)
        assert await problem_with(mailbox()) == "not_possible"


async def test_a_server_that_nobody_answers_on(lead_to: LeadTo) -> None:
    with socket.socket() as unused:
        unused.bind((HOST, 0))
        lead_to(unused.getsockname()[1])
        assert await problem_with(mailbox()) == "no_answer"


async def test_a_private_server_is_never_connected_to(lead_to: LeadTo) -> None:
    async with serve(ServerForTests(), "none") as server:
        lead_to(server.port)
        assert await problem_with(mailbox(587), PersonalMail(5)) == "private_server"

        assert not server.connected.is_set()


async def test_a_server_that_falls_silent_is_hung_up_on(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    async with serve_raw(tls=server_tls_context(authority, NAME)) as (port, hung_up):
        lead_to(port)
        assert await problem_with(mailbox(), mail(timeout_seconds=1)) == "no_answer"
        await asyncio.wait_for(hung_up.wait(), 3)


async def test_the_event_loop_of_the_web_server_hangs_up_as_well(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    def sign_in() -> SignInProblem:
        return asyncio.run(
            problem_with(mailbox(), mail(timeout_seconds=1)), loop_factory=uvloop.new_event_loop
        )

    async with serve_raw(tls=server_tls_context(authority, NAME)) as (port, hung_up):
        lead_to(port)
        assert await asyncio.to_thread(sign_in) == "no_answer"
        await asyncio.wait_for(hung_up.wait(), 3)


RESUME = Attachment(file_name="Résumé Asha.pdf", media_type="application/pdf", content=b"%PDF-1")
LETTER = OutgoingMessage(
    recipient="meera@orchard.example",
    subject="Application for Gardener: Asha Räo",
    text="Hello Meera,\n\nI have applied.",
    attachment=RESUME,
)


async def yes() -> bool:
    return True


async def send_letter(timeout_seconds: float = 5) -> MailOutcome:
    return await mail().send(mailbox(), "Asha Räo", LETTER, yes, timeout_seconds=timeout_seconds)


async def test_a_letter_goes_out_in_the_name_of_the_person_with_the_resume(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    begun: list[int] = []

    async with serve(ServerForTests(), "tls", server_tls_context(authority, NAME)) as server:
        lead_to(server.port)

        async def begin() -> bool:
            begun.append(len(server.received))
            return True

        outcome = await mail().send(mailbox(), "Asha Räo", LETTER, begin, timeout_seconds=5)

    assert outcome == "sent"
    assert begun == [0]
    [received] = server.received
    assert received.encrypted
    assert (received.sender, received.recipients) == (USERNAME, ["meera@orchard.example"])
    message = email.message_from_bytes(received.content, policy=email.policy.default)
    assert message["From"] == f"Asha Räo <{USERNAME}>"
    assert message["Subject"] == LETTER.subject
    body = message.get_body()
    assert body
    assert body.get_content().splitlines() == LETTER.text.splitlines()
    [attached] = message.iter_attachments()
    assert attached.get_filename() == RESUME.file_name
    assert attached.get_content_type() == "application/pdf"
    assert attached.get_content() == RESUME.content


async def test_nothing_is_sent_when_it_may_not_begin(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    async def no() -> bool:
        return False

    async with serve(ServerForTests(), "tls", server_tls_context(authority, NAME)) as server:
        lead_to(server.port)
        outcome = await mail().send(mailbox(), "Asha", LETTER, no, timeout_seconds=5)

    assert outcome == "not_begun"
    assert server.logins
    assert server.received == []


async def test_it_does_not_begin_when_the_mailbox_lets_nobody_in(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    async def begin() -> bool:
        raise AssertionError("it must not be asked")

    async with serve(ServerForTests(), "tls", server_tls_context(authority, NAME)) as server:
        lead_to(server.port)
        with pytest.raises(MailboxSignInError, match="refused"):
            await mail().send(
                mailbox(password=WRONG_PASSWORD), "Asha", LETTER, begin, timeout_seconds=5
            )


@pytest.mark.parametrize(
    ("command", "reply", "outcome"),
    [
        ("RCPT", "550 No such user {address}", "address_refused"),
        ("RCPT", "450 Try again later", "later"),
        ("MAIL", "553 Not your address", "refused"),
        ("DATA", "554 Looks like spam", "refused"),
        ("DATA", "451 Too busy", "later"),
    ],
)
async def test_what_the_mail_server_says_tells_whether_it_left(
    lead_to: LeadTo, authority: trustme.CA, command: str, reply: str, outcome: MailOutcome
) -> None:
    answers = ServerForTests(replies={command: reply})
    async with serve(answers, "tls", server_tls_context(authority, NAME)) as server:
        lead_to(server.port)
        assert await send_letter() == outcome

    assert server.received == []


async def test_without_an_answer_it_may_have_left(lead_to: LeadTo, authority: trustme.CA) -> None:
    async with serve(
        ServerForTests(silent_on="DATA"), "tls", server_tls_context(authority, NAME)
    ) as server:
        lead_to(server.port)
        assert await send_letter(0.5) == "unconfirmed"


async def test_a_lost_goodbye_does_not_make_it_unsent(
    lead_to: LeadTo, authority: trustme.CA
) -> None:
    async with serve(
        ServerForTests(drop_on_quit=True), "tls", server_tls_context(authority, NAME)
    ) as server:
        lead_to(server.port)
        assert await send_letter() == "sent"
