import asyncio
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import trustme
from aiosmtpd.smtp import SMTP, AuthResult, Envelope, LoginPassword, Session

from applywell.schemas.mail import SmtpSecurity

HOST = "127.0.0.1"
USERNAME = "jobs@example.com"
PASSWORD = 'pässwörd with "quotes" $ and #'


@dataclass
class Received:
    sender: str
    recipients: list[str]
    content: bytes
    encrypted: bool
    greeting: str


@dataclass
class MailServer:
    replies: dict[str, str] = field(default_factory=dict)
    smtputf8: bool = True
    offers_sign_in: bool = True
    drop_on_quit: bool = False
    silent_on: str | None = None
    reply_delay: float = 0
    injected_after_starttls: str = ""
    received: list[Received] = field(default_factory=list)
    logins: list[tuple[str, str]] = field(default_factory=list)
    connected: asyncio.Event = field(default_factory=asyncio.Event)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    stalled: asyncio.Event = field(default_factory=asyncio.Event)
    port: int = 0

    async def stall(self, command: str) -> None:
        await asyncio.sleep(self.reply_delay)
        if self.silent_on == command:
            self.stalled.set()
            await asyncio.Event().wait()

    async def handle_MAIL(
        self, server: SMTP, session: Session, envelope: Envelope, address: str, options: list[str]
    ) -> str:
        await self.stall("MAIL")
        if reply := self.replies.get("MAIL"):
            return reply
        envelope.mail_from = address
        envelope.mail_options.extend(options)
        return "250 OK"

    async def handle_RCPT(
        self, server: SMTP, session: Session, envelope: Envelope, address: str, options: list[str]
    ) -> str:
        await self.stall("RCPT")
        if reply := self.replies.get("RCPT"):
            return reply.format(address=address)
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server: SMTP, session: Session, envelope: Envelope) -> str:
        await self.stall("DATA")
        if reply := self.replies.get("DATA"):
            return reply.format(address=envelope.rcpt_tos[0])
        assert envelope.mail_from is not None
        assert isinstance(envelope.content, bytes)
        assert session.host_name is not None
        assert server.transport is not None
        self.received.append(
            Received(
                sender=envelope.mail_from,
                recipients=envelope.rcpt_tos,
                content=envelope.content,
                encrypted=server.transport.get_extra_info("sslcontext") is not None,
                greeting=session.host_name,
            )
        )
        return "250 OK"

    async def handle_QUIT(self, server: SMTP, session: Session, envelope: Envelope) -> str:
        if self.drop_on_quit:
            assert server.transport is not None
            server.transport.close()
        await self.stall("QUIT")
        return self.replies.get("QUIT", "221 Bye")

    def authenticate(
        self,
        server: SMTP,
        session: Session,
        envelope: Envelope,
        mechanism: str,
        auth_data: LoginPassword,
    ) -> AuthResult:
        login = (auth_data.login.decode(), auth_data.password.decode())
        self.logins.append(login)
        return AuthResult(success=login == (USERNAME, PASSWORD), handled=False)


class TrackedSMTP(SMTP):
    mail_server: MailServer

    async def push[Status: (str, bytes)](self, status: Status) -> None:
        injected = self.mail_server.injected_after_starttls
        if injected and status == "220 Ready to start TLS":
            await super().push(f"220 Ready to start TLS\r\n{injected}")
        else:
            await super().push(status)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.mail_server.connected.set()
        super().connection_made(transport)

    def connection_lost(self, error: Exception | None) -> None:
        self.mail_server.disconnected.set()
        super().connection_lost(error)


def server_tls_context(authority: trustme.CA, name: str = HOST) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    authority.issue_cert(name).configure_cert(context)
    return context


def trust(authority: trustme.CA, directory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = directory / "authority.pem"
    authority.cert_pem.write_to_path(bundle)
    monkeypatch.setenv("SSL_CERT_FILE", str(bundle))


@asynccontextmanager
async def serve(
    mail_server: MailServer, security: SmtpSecurity, tls: ssl.SSLContext | None = None
) -> AsyncGenerator[MailServer]:
    loop = asyncio.get_running_loop()
    sessions: list[TrackedSMTP] = []

    def session() -> TrackedSMTP:
        protocol = TrackedSMTP(
            mail_server,
            hostname="mail.example.com",
            enable_SMTPUTF8=mail_server.smtputf8,
            tls_context=tls if security == "starttls" else None,
            authenticator=mail_server.authenticate,
            # aiosmtpd hides AUTH from a connection it has not itself upgraded.
            auth_require_tls=security == "starttls" or not mail_server.offers_sign_in,
            loop=loop,
        )
        protocol.mail_server = mail_server
        sessions.append(protocol)
        return protocol

    server = await loop.create_server(session, HOST, 0, ssl=tls if security == "tls" else None)
    mail_server.port = server.sockets[0].getsockname()[1]
    try:
        yield mail_server
    finally:
        server.close()
        server.close_clients()
        await server.wait_closed()


async def complete_tls_handshake(
    context: ssl.SSLContext, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = context.wrap_bio(incoming, outgoing, server_side=True)
    while True:
        try:
            tls.do_handshake()
            break
        except ssl.SSLWantReadError:
            writer.write(outgoing.read())
            incoming.write(await reader.read(65536))
    writer.write(outgoing.read())


@asynccontextmanager
async def serve_raw(
    greeting: bytes = b"",
    tls: ssl.SSLContext | None = None,
    greeted: asyncio.Event | None = None,
) -> AsyncGenerator[tuple[int, asyncio.Event]]:
    """A server that only ever greets; `tls` is handshaken and then never answered again."""
    hung_up = asyncio.Event()

    async def talk(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if tls is not None:
            await complete_tls_handshake(tls, reader, writer)
        writer.write(greeting)
        if greeted is not None:
            greeted.set()
        while await reader.read(1024):
            pass
        hung_up.set()
        writer.close()

    server = await asyncio.start_server(talk, HOST, 0)
    try:
        yield server.sockets[0].getsockname()[1], hung_up
    finally:
        server.close()
        server.close_clients()
        await server.wait_closed()
