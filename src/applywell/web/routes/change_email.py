"""Changing the email address of an account, with a link to the new one where it is confirmed."""

import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import Annotated, Final

from fastapi import APIRouter, Form, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.db.accounts import AccountExistsError
from applywell.schemas.accounts import AccountEmail, LiveSession
from applywell.services.account_links import LinkNotUsableError
from applywell.services.account_paths import LINK_PATHS
from applywell.services.accounts import SessionEndedError, WrongCurrentPasswordError
from applywell.services.address_change import SameAddressError
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.services.time_in_words import wait_in_words
from applywell.web.access_forms import (
    NOT_AN_ADDRESS,
    FormState,
    Notice,
    client_host,
    form_page,
    read_address,
    too_many_attempts,
)
from applywell.web.context import AppContext
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.entering import (
    PASSWORD_NOT_CHECKED,
    UNREADABLE_PASSWORD,
    Entry,
    count_attempt,
    enter,
)
from applywell.web.link_pages import OLD_PAGE, PasswordForm, ended_link_page
from applywell.web.middleware.access import sign_in_required
from applywell.web.own_password import counting_own_password
from applywell.web.settings_answers import EMAIL_PATH, Done, path_after
from applywell.web.templating import templates

CONFIRM_PATH: Final = LINK_PATHS["change_address"]
SENT: Final = Notice(
    "Open the link in the email we are sending to your new address. It can take a few minutes. "
    "Look in the spam folder too. Until then, everything stays as it is.",
    title="Check your new mailbox",
)
NOT_CHANGED: Final = Notice(
    "Your email address was not changed. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)
MISSING_NEW: Final = "Enter your new email address."
MISSING_PASSWORD: Final = "Enter your current password."  # noqa: S105
WRONG_PASSWORD: Final = "That is not your current password. Try again."  # noqa: S105
SAME_ADDRESS: Final = "This is your email address now. Enter a different one."
TAKEN: Final = "Another account already uses this email address."
WRONG_WORDS: Final = "That is not the password of your account. Try again."

logger = logging.getLogger(__name__)
router = APIRouter()


class NewEmailForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    new_email: str = Field(default="", repr=False)
    current_password: SecretStr = SecretStr("")


@dataclass(frozen=True)
class Refusal:
    email_errors: tuple[str, ...] = ()
    password_errors: tuple[str, ...] = ()
    notice: Notice | None = None
    status_code: int = 422
    retry_after_seconds: float | None = None


async def change_page(
    request: Request,
    context: AppContext,
    user: LiveSession,
    typed: str = "",
    refusal: Refusal = Refusal(status_code=200),
) -> Response:
    response = templates.TemplateResponse(
        request,
        "change_email.html",
        {
            "email": user.account.email,
            "new_email": typed,
            "email_errors": refusal.email_errors,
            "password_errors": refusal.password_errors,
            "notice": refusal.notice,
            "emails_fail": refusal.notice is SENT and await context.links.emails_are_failing(),
            "confirms": context.settings.confirms_addresses,
            "action": EMAIL_PATH,
        },
        status_code=refusal.status_code,
    )
    if refusal.retry_after_seconds is not None:
        response.headers["Retry-After"] = str(math.ceil(refusal.retry_after_seconds))
    return response


def too_often(retry_after_seconds: float, *, asked_for_emails: bool) -> Refusal:
    errors = (f"Too many attempts. Try again in {wait_in_words(retry_after_seconds)}.",)
    return Refusal(
        email_errors=errors if asked_for_emails else (),
        password_errors=() if asked_for_emails else errors,
        status_code=429,
        retry_after_seconds=retry_after_seconds,
    )


REFUSALS: Final[Mapping[type[Exception], Refusal]] = {
    WrongCurrentPasswordError: Refusal(password_errors=(WRONG_PASSWORD,)),
    SameAddressError: Refusal(email_errors=(SAME_ADDRESS,)),
    AccountExistsError: Refusal(email_errors=(TAKEN,)),
    UnreadablePasswordHashError: Refusal(notice=UNREADABLE_PASSWORD, status_code=500),
    PasswordHashingUnavailableError: Refusal(notice=NOT_CHANGED, status_code=503),
    AttemptLimitsUnavailableError: Refusal(notice=NOT_CHANGED, status_code=503),
}


async def ask_for_change(
    request: Request, context: AppContext, user: LiveSession, form: NewEmailForm
) -> Refusal | None:
    new = read_address(form.new_email)
    has_password = bool(form.current_password.get_secret_value())
    if new is None or not has_password:
        wrong_address = NOT_AN_ADDRESS if form.new_email.strip() else MISSING_NEW
        return Refusal(
            email_errors=() if new else (wrong_address,),
            password_errors=() if has_password else (MISSING_PASSWORD,),
        )
    try:
        if limited := await _count_email(request, context, new):
            return limited
        async with counting_own_password(context, user.account.id):
            await context.address_change.ask(user, form.current_password, new)
    except TooManyAttemptsError as limit:
        return too_often(limit.retry_after_seconds, asked_for_emails=False)
    except tuple(REFUSALS) as error:
        refusal = REFUSALS[type(error)]
        if refusal.notice:
            logger.warning("An email address was not changed (%s)", type(error).__name__)
        return refusal
    return None


async def _count_email(request: Request, context: AppContext, new: AccountEmail) -> Refusal | None:
    if not context.settings.confirms_addresses:
        return None
    try:
        await context.attempt_limits.count_account_email(
            await context.accounts.stored_email(new), client_host(request)
        )
    except TooManyAttemptsError as limit:
        return too_often(limit.retry_after_seconds, asked_for_emails=True)
    return None


@router.get(EMAIL_PATH)
async def show_change(
    request: Request, context: Context, user: CurrentSession, sent: str = ""
) -> Response:
    refusal = Refusal(notice=SENT if sent else None, status_code=200)
    return await change_page(request, context, user, refusal=refusal)


@router.post(EMAIL_PATH)
async def change_email(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[NewEmailForm, Form()],
) -> Response:
    try:
        refusal = await ask_for_change(request, context, user, form)
    except SessionEndedError:
        return sign_in_required(request)
    if refusal:
        return await change_page(request, context, user, form.new_email, refusal)
    sent = context.settings.confirms_addresses
    return RedirectResponse(
        f"{EMAIL_PATH}?sent=1" if sent else path_after(Done.EMAIL), status_code=303
    )


@router.get(CONFIRM_PATH)
async def show_confirmation(
    request: Request, context: Context, link: str = "", retry: str = ""
) -> Response:
    """Changes nothing: a mail scanner opens links too."""
    try:
        asked = await context.address_change.asked_with(SecretStr(link))
    except LinkNotUsableError:
        return ended_link_page(request, "change_address")
    state = FormState(asked.new, notice=OLD_PAGE if retry else None)
    return confirm_page(request, context, link, state, 200)


def confirm_page(
    request: Request, context: AppContext, link: str, state: FormState, status_code: int
) -> Response:
    return form_page(request, context, "confirm_new_email.html", state, status_code, link=link)


@router.post(CONFIRM_PATH)
async def confirm(
    request: Request, context: Context, form: Annotated[PasswordForm, Form()], link: str = ""
) -> Response:
    refused = partial(confirm_page, request, context, link)
    token = SecretStr(link)
    try:
        asked = await context.address_change.asked_with(token)
        if not form.password.get_secret_value():
            return refused(FormState(asked.new, password_errors=("Enter your password.",)), 422)
        attempt = await count_attempt(request, context, asked.present)
        check = partial(context.address_change.confirm, token, form.password)
        return await enter(request, Entry(asked.new, attempt, check, WRONG_WORDS), refused)
    except LinkNotUsableError:
        return ended_link_page(request, "change_address", 409)
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, asked.new, limit.retry_after_seconds)
    except AttemptLimitsUnavailableError as error:
        logger.warning("No new address confirmed: the attempt could not be counted (%s)", error)
        return refused(FormState(asked.new, notice=PASSWORD_NOT_CHECKED), 503)
