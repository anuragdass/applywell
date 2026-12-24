import asyncio
import sys

from pydantic import ValidationError

from applywell.clients.mail import MailClient, MailError
from applywell.schemas.mail import OutgoingMessage
from applywell.startup import settings_or_exit

SUBJECT = "Applywell test email"
TEXT = "This is a test from Applywell. Your mail settings work."


def main() -> None:
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit("Give one email address to send the test email to.")
    settings = settings_or_exit()
    try:
        message = OutgoingMessage(recipient=sys.argv[1], subject=SUBJECT, text=TEXT)
    except ValidationError:
        sys.exit(
            "The test email was not sent: that is not a valid email address; it needs a public "
            "domain, not localhost or .local."
        )
    try:
        asyncio.run(MailClient(settings).send(message))
    except MailError as error:
        sys.exit(f"The test email was not sent: {error}.")
    sys.stdout.write(
        "The mail server accepted the test email; if it does not arrive, check the spam folder.\n"
    )


if __name__ == "__main__":
    main()
