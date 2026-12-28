"""Confirming an email address and choosing a new password, both by a link from an email."""

import logging
from collections.abc import Callable
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Form, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.schemas.account_emails import LinkPurpose
from applywell.schemas.accounts import AccountEmail, SignUp
from applywell.services.account_links import LinkNotUsableError
from applywell.services.account_paths import FORGOTTEN_PATH, LINK_PATHS, LOGIN_PATH
from applywell.services.passwords import PasswordHashingUnavailableError
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.web.access_forms import (
    MISSING_EMAIL,
    NOT_AN_ADDRESS,
    FormState,
    Notice,
    client_host,
    form_page,
    too_many_attempts,
)
from applywell.web.check_email import (
    CONFIRMATION_SENT,
    RESET_SENT,
    CheckEmail,
    check_email_page,
)
from applywell.web.context import AppContext
from applywell.web.cookies import SESSION_COOKIE, clear_cookie
from applywell.web.dependencies import Context
from applywell.web.entering import PASSWORD_NOT_CHECKED, Entry, enter
from applywell.web.middleware.access import NEW_CONFIRMATION_PATH
from applywell.web.new_password import new_password_errors
from applywell.web.templating import templates

CONFIRM_PATH = LINK_PATHS["confirm_address"]
RESET_PATH = LINK_PATHS["reset_password"]
OLD_PAGE = Notice("That page was too old to use. Try again.")
EMAIL_NOT_SENT = Notice(
    "No email was sent. Try again in a moment.", tone="danger", title=f"{PRODUCT_NAME} is busy"
)
PASSWORD_NOT_CHANGED = Notice(
    "Your password was not changed. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)
WRONG_WORDS = (
    "That is not the password of this account. Try again, or choose a new one with "
    "“Forgot your password?”."
)

logger = logging.getLogger(__name__)
router = APIRouter()


class AddressForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    email: str = Field(default="", repr=False)


class PasswordForm(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    password: SecretStr = SecretStr("")


def read_address(typed: str) -> AccountEmail | None:
    try:
        return SignUp(email=typed, password=SecretStr(""))
    except ValidationError:
        return None


def ended_link_page(request: Request, purpose: LinkPurpose, status_code: int = 200) -> Response:
    again = NEW_CONFIRMATION_PATH if purpose == "confirm_address" else FORGOTTEN_PATH
    return templates.TemplateResponse(
        request, "link_ended.html", {"again_path": again}, status_code=status_code
    )


async def send_link(
    request: Request, context: AppContext, typed: str, purpose: LinkPurpose, sent: CheckEmail
) -> Response:
    def refused(state: FormState, status_code: int = 422) -> Response:
        return request_page(request, context, purpose, state, status_code)

    address = read_address(typed)
    if address is None:
        error = NOT_AN_ADDRESS if typed.strip() else MISSING_EMAIL
        return refused(FormState(typed, email_errors=(error,)))
    try:
        await context.attempt_limits.count_account_email(
            await context.accounts.stored_email(address), client_host(request)
        )
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, typed, limit.retry_after_seconds, has_password=False)
    except AttemptLimitsUnavailableError as error:
        logger.warning("No link sent: the request could not be counted (%s)", error)
        return refused(FormState(typed, notice=EMAIL_NOT_SENT), 503)
    await context.links.request(address, purpose)
    return await check_email_page(request, context, sent, address.email)


def request_page(
    request: Request,
    context: AppContext,
    purpose: LinkPurpose,
    state: FormState,
    status_code: int = 200,
) -> Response:
    return form_page(request, context, "request_link.html", state, status_code, purpose=purpose)


@router.get(NEW_CONFIRMATION_PATH)
async def show_new_confirmation(request: Request, context: Context, retry: str = "") -> Response:
    if not context.settings.confirms_addresses:
        return RedirectResponse(LOGIN_PATH, status_code=303)
    state = FormState(notice=OLD_PAGE if retry else None)
    return request_page(request, context, "confirm_address", state)


@router.post(NEW_CONFIRMATION_PATH)
async def send_new_confirmation(
    request: Request, context: Context, form: Annotated[AddressForm, Form()]
) -> Response:
    if not context.settings.confirms_addresses:
        return RedirectResponse(LOGIN_PATH, status_code=303)
    return await send_link(request, context, form.email, "confirm_address", CONFIRMATION_SENT)


@router.get(FORGOTTEN_PATH)
async def show_forgotten_password(request: Request, context: Context, retry: str = "") -> Response:
    if not context.settings.confirms_addresses:
        return templates.TemplateResponse(request, "forgotten_password_local.html")
    state = FormState(notice=OLD_PAGE if retry else None)
    return request_page(request, context, "reset_password", state)


@router.post(FORGOTTEN_PATH)
async def send_reset_link(
    request: Request, context: Context, form: Annotated[AddressForm, Form()]
) -> Response:
    if not context.settings.confirms_addresses:
        return RedirectResponse(FORGOTTEN_PATH, status_code=303)
    return await send_link(request, context, form.email, "reset_password", RESET_SENT)


@router.get(CONFIRM_PATH)
async def show_confirmation(
    request: Request, context: Context, link: str = "", retry: str = ""
) -> Response:
    return await show_link_form(request, context, link, "confirm_address", old_page=bool(retry))


@router.get(RESET_PATH)
async def show_reset(
    request: Request, context: Context, link: str = "", retry: str = ""
) -> Response:
    return await show_link_form(request, context, link, "reset_password", old_page=bool(retry))


async def show_link_form(
    request: Request, context: AppContext, link: str, purpose: LinkPurpose, *, old_page: bool
) -> Response:
    """Changes nothing: a mail scanner opens links too."""
    try:
        account = await context.links.account_of(SecretStr(link), purpose)
    except LinkNotUsableError:
        return ended_link_page(request, purpose)
    state = FormState(account.email, notice=OLD_PAGE if old_page else None)
    return link_form(request, context, purpose, link)(state, 200)


def link_form(
    request: Request, context: AppContext, purpose: LinkPurpose, link: str
) -> Callable[[FormState, int], Response]:
    template = "confirm_email.html" if purpose == "confirm_address" else "reset_password.html"

    def page(state: FormState, status_code: int) -> Response:
        return form_page(request, context, template, state, status_code, link=link)

    return page


@router.post(CONFIRM_PATH)
async def confirm(
    request: Request, context: Context, form: Annotated[PasswordForm, Form()], link: str = ""
) -> Response:
    refused = link_form(request, context, "confirm_address", link)
    token = SecretStr(link)
    try:
        account = await context.links.account_of(token, "confirm_address")
        if not form.password.get_secret_value():
            return refused(FormState(account.email, password_errors=("Enter your password.",)), 422)
        attempt = await context.attempt_limits.count_sign_in(account.email, client_host(request))
        check = partial(context.links.confirm, token, form.password)
        return await enter(request, Entry(account.email, attempt, check, WRONG_WORDS), refused)
    except LinkNotUsableError:
        return ended_link_page(request, "confirm_address", 409)
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, account.email, limit.retry_after_seconds)
    except AttemptLimitsUnavailableError as error:
        logger.warning("No address confirmed: the attempt could not be counted (%s)", error)
        return refused(FormState(account.email, notice=PASSWORD_NOT_CHECKED), 503)


@router.post(RESET_PATH)
async def reset_password(
    request: Request, context: Context, form: Annotated[PasswordForm, Form()], link: str = ""
) -> Response:
    refused = link_form(request, context, "reset_password", link)
    token = SecretStr(link)
    try:
        account = await context.links.account_of(token, "reset_password")
        if errors := new_password_errors(account.email, form.password):
            return refused(FormState(account.email, password_errors=errors), 422)
        await context.links.reset_password(token, form.password)
    except LinkNotUsableError:
        return ended_link_page(request, "reset_password", 409)
    except PasswordHashingUnavailableError:
        logger.warning("A password was not reset: it could not be hashed")
        return refused(FormState(account.email, notice=PASSWORD_NOT_CHANGED), 503)
    context.broker.close_account(account.id)
    response = RedirectResponse(f"{LOGIN_PATH}?changed=1", status_code=303)
    clear_cookie(response, context.settings, SESSION_COOKIE)
    return response
