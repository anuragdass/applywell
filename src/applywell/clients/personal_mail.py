"""Signs in to the mailbox of a person."""

import asyncio
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from aiosmtplib import SMTP, SMTPAuthenticationError, SMTPException

from applywell.clients.mail import Connection
from applywell.clients.public_address import (
    MayReach,
    PrivateServerError,
    UnknownServerError,
    connect_to,
    is_public,
)
from applywell.schemas.connected_mailbox import MailboxSignIn, SignInProblem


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
        problem: SignInProblem | None = None
        try:
            async with asyncio.timeout(self._timeout_seconds), self._signed_in(mailbox):
                pass
        except (SMTPException, OSError, UnknownServerError, PrivateServerError) as error:
            problem = _problem_of(error)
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
