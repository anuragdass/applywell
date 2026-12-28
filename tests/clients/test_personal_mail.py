import asyncio
import socket
import traceback
from collections.abc import Callable
from pathlib import Path

import pytest
import trustme
import uvloop
from pydantic import SecretStr

from applywell.clients import personal_mail
from applywell.clients.personal_mail import MailboxSignInError, PersonalMail
from applywell.clients.public_address import MayReach, connect_to
from applywell.schemas.connected_mailbox import (
    MailboxSignIn,
    MailPort,
    MailServer,
    SignInProblem,
)
from applywell.schemas.mail import SmtpSecurity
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
