"""Signs in to the mailbox of a person and sends from it."""

import asyncio
import ssl
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from typing import Final, Literal

from aiosmtplib import (
    SMTP,
    SMTPAuthenticationError,
    SMTPException,
    SMTPNotSupported,
    SMTPRecipientsRefused,
    SMTPResponseException,
)

from applywell.clients.mail import Connection, compose
from applywell.clients.public_address import (
    MayReach,
    PrivateServerError,
    UnknownServerError,
    connect_to,
    is_public,
)
from applywell.schemas.connected_mailbox import MailboxSignIn, SignInProblem
from applywell.schemas.mail import Mailbox, OutgoingMessage

type MailOutcome = Literal[
    "sent", "not_begun", "later", "address_refused", "refused", "unconfirmed"
]
"""Only after `unconfirmed` can the message have arrived without a word of the mail server."""

_REFUSED_FOR_NOW: Final = range(400, 500)
_REFUSED_FOR_GOOD: Final = range(500, 600)


class MailboxSignInError(Exception):
    def __init__(self, problem: SignInProblem) -> None:
        super().__init__(problem)
        self.problem = problem


class PersonalMail:
    def __init__(self, timeout_seconds: float, *, may_reach: MayReach = is_public) -> None:
        self._timeout_seconds = timeout_seconds
        self._may_reach = may_reach
        self._tls_context = ssl.create_default_context()

    async def check_sign_in(self, mailbox: MailboxSignIn) -> None:
        async with self._open(mailbox):
            pass

    async def send(
        self,
        mailbox: MailboxSignIn,
        sender_name: str,
        message: OutgoingMessage,
        begin: Callable[[], Awaitable[bool]],
        *,
        timeout_seconds: float,
    ) -> MailOutcome:
        """`begin` is asked once the mail server has let the app in, right before it gets the
        message. When it says no, nothing is sent."""
        email = compose(Mailbox(display_name=sender_name, address=mailbox.address), message)
        async with self._open(mailbox) as smtp:
            if not await begin():
                return "not_begun"
            try:
                async with asyncio.timeout(timeout_seconds):
                    await smtp.send_message(
                        email,
                        sender=mailbox.address,
                        recipients=[message.recipient],
                        timeout=timeout_seconds,
                    )
            except (SMTPException, OSError) as error:
                return _outcome_of(error)
        return "sent"

    @asynccontextmanager
    async def _open(self, mailbox: MailboxSignIn) -> AsyncGenerator[SMTP]:
        problem: SignInProblem | None = None
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(self._timeout_seconds):
                    smtp = await stack.enter_async_context(self._signed_in(mailbox))
            except (SMTPException, OSError, UnknownServerError, PrivateServerError) as error:
                problem = _problem_of(error)
            else:
                yield smtp
        # Raised out here so that the library's error, which can hold the address, is not kept.
        if problem is not None:
            raise MailboxSignInError(problem)

    @asynccontextmanager
    async def _signed_in(self, mailbox: MailboxSignIn) -> AsyncGenerator[SMTP]:
        server = mailbox.server
        connection = await connect_to(server.host, server.port, self._may_reach)
        smtp = Connection(
            hostname=server.host,
            sock=connection,
            use_tls=server.encrypted_from_the_start,
            start_tls=False,
            tls_context=self._tls_context,
            timeout=self._timeout_seconds,
            local_hostname=mailbox.address.rsplit("@", 1)[1],
        )
        try:
            await smtp.connect()
            if not server.encrypted_from_the_start:
                await smtp.ehlo()
                if not smtp.supports_extension("starttls"):
                    raise MailboxSignInError("not_secure")
                await smtp.starttls()
            await smtp.ehlo()
            if not smtp.supported_auth_methods:
                raise MailboxSignInError("not_possible")
            await smtp.login(mailbox.address, mailbox.app_password.get_secret_value())
            yield smtp
            with suppress(SMTPException, OSError):
                await smtp.quit()
        finally:
            smtp.close()
            connection.close()


def _problem_of(error: Exception) -> SignInProblem:
    match error:
        case UnknownServerError():
            return "unknown_server"
        case PrivateServerError():
            return "private_server"
        case SMTPAuthenticationError():
            return "refused"
    if any(isinstance(cause, ssl.SSLError) for cause in (error, error.__cause__)):
        return "not_secure"
    return "no_answer"


def _outcome_of(error: Exception) -> MailOutcome:
    match error:
        case SMTPNotSupported():
            return "address_refused"
        case SMTPRecipientsRefused(recipients=refused):
            return "later" if refused[0].code in _REFUSED_FOR_NOW else "address_refused"
        case SMTPResponseException(code=code) if code in _REFUSED_FOR_NOW:
            return "later"
        case SMTPResponseException(code=code) if code in _REFUSED_FOR_GOOD:
            return "refused"
    return "unconfirmed"
