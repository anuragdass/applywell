"""Connecting the person's own mailbox, and taking it away again."""

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Form, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.clients.personal_mail import MailboxSignInError
from applywell.schemas.accounts import LiveSession
from applywell.schemas.connected_mailbox import (
    GMAIL,
    ConnectedMailbox,
    MailboxSignIn,
    MailServer,
    SignInProblem,
)
from applywell.services.accounts import SessionEndedError, WrongCurrentPasswordError
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.services.time_in_words import wait_in_words
from applywell.services.waiting_alerts import EMAILS_PATH
from applywell.web.access_forms import NOT_AN_ADDRESS, Notice
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.entering import UNREADABLE_PASSWORD
from applywell.web.middleware.access import sign_in_required
from applywell.web.own_password import counting_own_password
from applywell.web.settings_answers import MAILBOX_PATH, Done, path_after
from applywell.web.templating import templates

DISCONNECT_PATH: Final = f"{MAILBOX_PATH}/disconnect"
SENDING_PATH: Final = f"{MAILBOX_PATH}/sending"
APP_PASSWORDS_URL: Final = "https://myaccount.google.com/apppasswords"
MISSING_OWN_PASSWORD: Final = f"Enter the password of your {PRODUCT_NAME} account."
WRONG_OWN_PASSWORD: Final = f"That is not the password of your {PRODUCT_NAME} account."
NOT_UNDERSTOOD: Final = "Tick this box if emails may be sent without you reading them first."
NOT_CONNECTED: Final = Notice(
    "Your mailbox was not connected. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)
NOT_REACHED: Final = Notice(
    "Gmail did not answer. Check the internet connection and try again.",
    tone="danger",
    title="Your mailbox was not connected",
)
_DONE: Final[Mapping[str, Notice]] = {
    "automatic": Notice(
        "New emails to recruiters are now sent without asking you. Those that already wait for "
        "you still wait."
    ),
    "asking": Notice(
        "You are asked before an email is sent. Those that were not sent yet wait for you."
    ),
}
_SERVER_PROBLEMS: Final[Mapping[SignInProblem, str]] = {
    "unknown_server": "There is no server with this name. Check the spelling.",
    "private_server": "This server is inside a private network, so it cannot be used here.",
    "no_answer": "This server did not answer. Check its name, or try the other port.",
    "not_secure": "This server has no secure connection, so your password was not sent to it.",
    "not_possible": "This server offers no way to sign in with an app password.",
}
_FIELDS: Final[Mapping[str, tuple[str, str]]] = {
    "address": ("address", NOT_AN_ADDRESS),
    "server": ("host", "Enter only the name of the server, such as smtp.example.com."),
    "app_password": ("app_password", "Enter the app password of this mailbox."),
}

logger = logging.getLogger(__name__)
router = APIRouter()


class MailboxForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    address: str = Field(default="", repr=False)
    app_password: SecretStr = SecretStr("")
    host: str = Field(default="", repr=False)
    port: Literal["465", "587"] = "465"
    current_password: SecretStr = SecretStr("")


class SendingForm(BaseModel):
    automatic: bool
    understood: bool = False


@dataclass(frozen=True)
class Refusal:
    errors: Mapping[str, tuple[str, ...]]
    notice: Notice | None = None
    status_code: int = 422
    retry_after_seconds: float | None = None


NOTHING_WRONG: Final = Refusal(errors={}, status_code=200)
_REFUSALS: Final[Mapping[type[Exception], Refusal]] = {
    WrongCurrentPasswordError: Refusal({"current_password": (WRONG_OWN_PASSWORD,)}),
    UnreadablePasswordHashError: Refusal({}, UNREADABLE_PASSWORD, 500),
    PasswordHashingUnavailableError: Refusal({}, NOT_CONNECTED, 503),
    AttemptLimitsUnavailableError: Refusal({}, NOT_CONNECTED, 503),
}


async def mailbox_page(
    request: Request,
    context: AppContext,
    user: LiveSession,
    form: MailboxForm | None = None,
    refusal: Refusal = NOTHING_WRONG,
) -> Response:
    mailboxes, account_id = context.mailboxes, user.account.id
    connected = await mailboxes.find(account_id)
    response = templates.TemplateResponse(
        request,
        "mailbox.html",
        {
            "offered": mailboxes.are_offered,
            "local_mode": context.settings.debug,
            "mailbox": connected,
            "usable": connected is not None and await mailboxes.is_usable(account_id),
            "form": form or _filled_in(connected, user.account.email),
            "was_refused": form is not None,
            "errors": refusal.errors,
            "notice": refusal.notice,
            "app_passwords_url": APP_PASSWORDS_URL,
            "action": MAILBOX_PATH,
            "disconnect_path": DISCONNECT_PATH,
            "sending_path": SENDING_PATH,
            "emails_path": EMAILS_PATH,
            "emails_per_day": context.settings.recruiter_emails_per_day,
        },
        status_code=refusal.status_code,
    )
    if refusal.retry_after_seconds is not None:
        response.headers["Retry-After"] = str(math.ceil(refusal.retry_after_seconds))
    return response


def _filled_in(connected: ConnectedMailbox | None, own_address: str) -> MailboxForm:
    if connected is None:
        return MailboxForm(address=own_address)
    of_gmail = connected.server == GMAIL
    return MailboxForm(
        address=connected.address,
        host="" if of_gmail else connected.server.host,
        port="465" if connected.server.encrypted_from_the_start else "587",
    )


def _read(form: MailboxForm) -> MailboxSignIn | Refusal:
    typed_password = form.app_password.get_secret_value()
    uses_gmail = not form.host.strip()
    server: object = GMAIL if uses_gmail else {"host": form.host, "port": int(form.port)}
    has_own_password = bool(form.current_password.get_secret_value())
    errors = {} if has_own_password else {"current_password": (MISSING_OWN_PASSWORD,)}
    try:
        mailbox = MailboxSignIn.model_validate(
            {
                "address": form.address.strip(),
                "server": server,
                # Gmail shows it in four groups, and the spaces are not part of it.
                "app_password": "".join(typed_password.split()) if uses_gmail else typed_password,
            }
        )
    except ValidationError as invalid:
        wrong = {str(error["loc"][0]) for error in invalid.errors()}
        found = {field: (words,) for name, (field, words) in _FIELDS.items() if name in wrong}
        return Refusal(found | errors)
    return Refusal(errors) if errors else mailbox


def _not_signed_in(problem: SignInProblem, server: MailServer) -> Refusal:
    of_gmail = server == GMAIL
    if problem == "refused":
        words = "The mail server did not accept this address with this app password."
        hint = " It is not the password you sign in to Google with." if of_gmail else ""
        return Refusal({"app_password": (words + hint,)})
    if of_gmail:
        return Refusal({}, NOT_REACHED, 503)
    return Refusal({"host": (_SERVER_PROBLEMS[problem],)})


async def _connect(context: AppContext, user: LiveSession, form: MailboxForm) -> Refusal | None:
    mailbox = _read(form)
    if isinstance(mailbox, Refusal):
        return mailbox
    try:
        # A sign-in that the mail server refuses stays counted too, so that nobody tries many.
        async with counting_own_password(context, user.account.id):
            await context.mailboxes.connect(user, form.current_password, mailbox)
    except TooManyAttemptsError as limit:
        wait = wait_in_words(limit.retry_after_seconds)
        return Refusal(
            {"current_password": (f"Too many attempts. Try again in {wait}.",)},
            status_code=429,
            retry_after_seconds=limit.retry_after_seconds,
        )
    except MailboxSignInError as error:
        logger.info("A mailbox was not connected (%s)", error.problem)
        return _not_signed_in(error.problem, mailbox.server)
    except tuple(_REFUSALS) as error:
        refusal = _REFUSALS[type(error)]
        if refusal.notice:
            logger.warning("A mailbox was not connected (%s)", type(error).__name__)
        return refusal
    return None


@router.get(MAILBOX_PATH)
async def show_mailbox(
    request: Request, context: Context, user: CurrentSession, done: str = ""
) -> Response:
    said = Refusal({}, _DONE.get(done), 200)
    return await mailbox_page(request, context, user, refusal=said)


@router.post(MAILBOX_PATH)
async def connect_mailbox(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[MailboxForm, Form()],
) -> Response:
    if not context.mailboxes.are_offered:
        return await mailbox_page(request, context, user)
    try:
        refusal = await _connect(context, user, form)
    except SessionEndedError:
        return sign_in_required(request)
    if refusal:
        return await mailbox_page(request, context, user, form, refusal)
    return RedirectResponse(path_after(Done.MAILBOX), status_code=303)


@router.post(DISCONNECT_PATH)
async def disconnect_mailbox(context: Context, user: CurrentSession) -> Response:
    await context.mailboxes.disconnect(user.account.id)
    return RedirectResponse(path_after(Done.NO_MAILBOX), status_code=303)


@router.post(SENDING_PATH)
async def choose_sending(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[SendingForm, Form()],
) -> Response:
    """Whether emails wait for the person before they are sent."""
    if form.automatic and not form.understood:
        refusal = Refusal({"understood": (NOT_UNDERSTOOD,)})
        return await mailbox_page(request, context, user, refusal=refusal)
    done = await context.mailboxes.send_automatically(user.account.id, turned_on=form.automatic)
    said = f"?done={'automatic' if form.automatic else 'asking'}" if done else ""
    return RedirectResponse(f"{MAILBOX_PATH}{said}", status_code=303)
