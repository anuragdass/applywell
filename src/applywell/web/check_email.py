"""Sends a person to their mailbox. It never says whether an address has an account."""

from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import Response

from applywell.services.account_paths import FORGOTTEN_PATH, LOGIN_PATH
from applywell.web.access_forms import FormState, form_page
from applywell.web.context import AppContext
from applywell.web.middleware.access import NEW_CONFIRMATION_PATH, SIGN_UP_PATH


@dataclass(frozen=True)
class CheckEmail:
    title: str
    before_address: str
    after_address: str
    again: str
    again_path: str
    otherwise: str = "Go to sign in"
    otherwise_path: str = LOGIN_PATH


REGISTERED = CheckEmail(
    title="Check your email",
    otherwise="Use another email address",
    otherwise_path=SIGN_UP_PATH,
    before_address="We are sending an email to",
    after_address=". Open the link in it to finish creating your account.",
    again="Send it again",
    again_path=NEW_CONFIRMATION_PATH,
)
NOT_CONFIRMED = CheckEmail(
    title="Confirm your email address first",
    before_address="Your password is right. Now show that you can read the email of",
    after_address=". Open the link we sent there when you signed up, or get a new one.",
    again="Send a new link",
    again_path=NEW_CONFIRMATION_PATH,
)
CONFIRMATION_SENT = CheckEmail(
    title="Check your email",
    before_address="If there is an account for",
    after_address=", an email with a new link is on its way.",
    again="Send it again",
    again_path=NEW_CONFIRMATION_PATH,
)
RESET_SENT = CheckEmail(
    title="Check your email",
    before_address="If there is an account for",
    after_address=", an email with a link to choose a new password is on its way.",
    again="Send it again",
    again_path=FORGOTTEN_PATH,
)


async def check_email_page(
    request: Request, context: AppContext, page: CheckEmail, email: str
) -> Response:
    failing = await context.links.emails_are_failing()
    return form_page(
        request, context, "check_email.html", FormState(email), page=page, emails_fail=failing
    )
