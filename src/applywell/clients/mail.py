import asyncio
import ssl
from contextlib import suppress
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol, runtime_checkable

from aiosmtplib import (
    SMTP,
    SMTPAuthenticationError,
    SMTPDataError,
    SMTPException,
    SMTPNotSupported,
    SMTPRecipientsRefused,
    SMTPResponseException,
    SMTPSenderRefused,
)

from applywell.config import Settings
from applywell.schemas.mail import Mailbox, OutgoingMessage, SmtpSecurity

DEFAULT_PORTS: dict[SmtpSecurity, int] = {"starttls": 587, "tls": 465, "none": 25}
FIRST_PERMANENT_CODE = 500
AUTHENTICATION_REQUIRED_CODE = 530
CONNECTION_VARIABLES = "SMTP_HOST, SMTP_PORT and SMTP_SECURITY"


class MailError(Exception):
    pass


class MailNotConfiguredError(MailError):
    pass


class MailTemporaryError(MailError):
    pass


class MailRejectedError(MailError):
    pass


def header_address(address: str, display_name: str = "") -> Address:
    username, domain = address.rsplit("@", 1)
    return Address(display_name, username, domain)


def compose(sender: Mailbox, message: OutgoingMessage) -> EmailMessage:
    email = EmailMessage()
    email["From"] = header_address(sender.address, sender.display_name)
    email["To"] = header_address(message.recipient)
    email["Subject"] = message.subject
    email["Date"] = formatdate(usegmt=True)
    email["Message-ID"] = make_msgid(domain=sender.domain)
    email.set_content(message.text)
    if message.html is not None:
        email.add_alternative(message.html, subtype="html")
    if message.attachment is not None:
        main_type, _, sub_type = message.attachment.media_type.partition("/")
        email.add_attachment(
            message.attachment.content,
            maintype=main_type,
            subtype=sub_type,
            filename=message.attachment.file_name,
        )
    return email


def reply_error(code: int, problem: str) -> MailError:
    kind = MailRejectedError if code >= FIRST_PERMANENT_CODE else MailTemporaryError
    return kind(f"{problem} (reply {code})")


def describe_reply(error: SMTPException) -> MailError | None:
    match error:
        case SMTPRecipientsRefused(recipients=refused):
            code = refused[0].code
            problem = (
                "the mail server refused the recipient address; check the address, or "
                "SMTP_USERNAME and SMTP_PASSWORD if it only delivers for signed-in users"
            )
        case SMTPAuthenticationError(code=code):
            problem = "the mail server refused the sign-in; check SMTP_USERNAME and SMTP_PASSWORD"
        case SMTPSenderRefused(code=code):
            problem = "the mail server refused the sender; check SMTP_FROM"
        case SMTPDataError(code=code):
            problem = (
                "the mail server refused the message; check that SMTP_FROM is an address it "
                "lets you send from, and your provider's sending rules"
            )
        case SMTPResponseException(code=code):
            problem = f"the mail server refused the request; check {CONNECTION_VARIABLES}"
        case _:
            return None
    if code == AUTHENTICATION_REQUIRED_CODE:
        problem = (
            "the mail server wants a sign-in or an encrypted connection first; check "
            "SMTP_USERNAME, SMTP_PASSWORD and SMTP_SECURITY"
        )
    return reply_error(code, problem)


def describe_connection_failure(error: SMTPException | OSError) -> MailError:
    causes = (error, error.__cause__)
    if any(isinstance(cause, ssl.SSLCertVerificationError) for cause in causes):
        return MailRejectedError(
            "the mail server's certificate is not trusted or is for another name; check SMTP_HOST"
        )
    # An end of stream during the handshake is a dropped connection, not a TLS mismatch.
    if any(
        isinstance(cause, ssl.SSLError) and not isinstance(cause, ssl.SSLEOFError)
        for cause in causes
    ):
        return MailRejectedError(
            "a secure connection could not be set up; check SMTP_PORT and SMTP_SECURITY"
        )
    if isinstance(error, TimeoutError):
        return MailTemporaryError(
            f"the mail server did not answer in time; check {CONNECTION_VARIABLES}, "
            "or raise SMTP_TIMEOUT_SECONDS"
        )
    return MailTemporaryError(
        f"the connection to the mail server failed; check {CONNECTION_VARIABLES}"
    )


def describe_failure(error: SMTPException | OSError) -> MailError:
    # The server's reply text is never repeated: it can quote the recipient.
    if isinstance(error, SMTPNotSupported):
        return MailRejectedError(
            "the mail server cannot handle international characters in an email address; "
            "check SMTP_FROM and the recipient"
        )
    if isinstance(error, SMTPException) and (refusal := describe_reply(error)):
        return refusal
    if isinstance(error, OSError):
        return describe_connection_failure(error)
    return MailRejectedError(
        "the mail server offers no way to sign in that works here; "
        "check SMTP_USERNAME, SMTP_PORT and SMTP_SECURITY"
    )


@runtime_checkable
class Abortable(Protocol):
    """Not every transport of an event loop is one of asyncio's own."""

    def abort(self) -> None: ...


class Connection(SMTP):
    # A graceful close waits for the peer: a stalled server would keep the socket open long after.
    def close(self) -> None:
        if isinstance(self.transport, Abortable):
            self.transport.abort()
        super().close()


class MailClient:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._tls_context = ssl.create_default_context()

    async def send(self, message: OutgoingMessage) -> None:
        settings = self._settings
        sender = settings.smtp_from
        if settings.smtp_host is None or sender is None:
            raise MailNotConfiguredError("email is not set up; set SMTP_HOST and SMTP_FROM")
        email = compose(sender, message)
        smtp = Connection(
            hostname=settings.smtp_host,
            port=settings.smtp_port or DEFAULT_PORTS[settings.smtp_security],
            use_tls=settings.smtp_security == "tls",
            start_tls=False,
            tls_context=self._tls_context,
            timeout=settings.smtp_timeout_seconds,
            local_hostname=sender.domain,
        )
        deadline = asyncio.get_running_loop().time() + settings.smtp_timeout_seconds
        failure: MailError | None = None
        try:
            async with asyncio.timeout_at(deadline):
                await self._open_session(smtp)
                await smtp.send_message(
                    email, sender=sender.address, recipients=[message.recipient]
                )
            # The server has the message now: reporting a failed QUIT would get it sent twice.
            with suppress(SMTPException, OSError):
                async with asyncio.timeout_at(deadline):
                    await smtp.quit()
        except (SMTPException, OSError) as error:
            failure = describe_failure(error)
        finally:
            smtp.close()
        # Raised out here so the library's error, which holds the recipient, is not its context.
        if failure is not None:
            raise failure

    async def _open_session(self, smtp: SMTP) -> None:
        settings = self._settings
        await smtp.connect()
        if settings.smtp_security == "starttls":
            await smtp.ehlo()
            if not smtp.supports_extension("starttls"):
                raise MailRejectedError(
                    "the mail server does not offer STARTTLS; check SMTP_PORT and SMTP_SECURITY"
                )
            await smtp.starttls()
        if settings.smtp_username is not None and settings.smtp_password is not None:
            await smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
