import logging
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Form, Request
from pydantic import ValidationError
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.db.accounts import AccountExistsError
from applywell.schemas.accounts import AccessForm, Credentials, SignUp, SignUpForm
from applywell.services.account_paths import LOGIN_PATH
from applywell.services.accounts import InvalidCredentialsError, SignUpClosedError
from applywell.services.passwords import PasswordHashingUnavailableError
from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.services.setup_code import is_setup_code
from applywell.web.access_forms import (
    MISSING_EMAIL,
    NOT_AN_ADDRESS,
    FormState,
    Notice,
    client_host,
    form_page,
    too_many_attempts,
)
from applywell.web.check_email import REGISTERED, check_email_page
from applywell.web.context import AppContext, find_user_session
from applywell.web.cookies import SESSION_COOKIE, alerts_browser, clear_cookie
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.entering import (
    PASSWORD_NOT_CHECKED,
    Entry,
    count_attempt,
    enter,
    signed_in_response,
)
from applywell.web.middleware.access import SIGN_OUT_PATH, SIGN_UP_PATH
from applywell.web.new_password import new_password_errors
from applywell.web.templating import templates

WRONG_CREDENTIALS = "That email address or password is not right. Try again."
WRONG_SETUP_CODE = "That is not the setup code of this server. Run the command again and copy it."
EMAIL_TAKEN = "An account with this email address already exists. Sign in instead."

logger = logging.getLogger(__name__)
router = APIRouter()

ACCOUNT_NOT_CREATED = Notice(
    "Your account was not created. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)


def closed_sign_up_page(request: Request, status_code: int = 200) -> Response:
    return templates.TemplateResponse(
        request, "signup.html", {"closed": True}, status_code=status_code
    )


def wrong_credentials(email: str) -> FormState:
    return FormState(email, password_errors=(WRONG_CREDENTIALS,))


def parse_credentials(form: AccessForm) -> Credentials:
    try:
        return Credentials(email=form.email, password=form.password)
    except ValidationError:
        raise InvalidCredentialsError from None


def parse_sign_up(form: AccessForm) -> SignUp | None:
    try:
        return SignUp(email=form.email, password=form.password)
    except ValidationError:
        return None


def setup_code_errors(context: AppContext, typed: str) -> tuple[str, ...]:
    settings = context.settings
    if not settings.needs_setup_code or is_setup_code(typed, settings.secret_key):
        return ()
    return (WRONG_SETUP_CODE if typed.strip() else "Enter the setup code.",)


async def register_and_sign_in(
    request: Request,
    context: AppContext,
    new: SignUp,
    refused: Callable[[FormState, int], Response],
) -> Response:
    try:
        if context.settings.confirms_addresses:
            await context.accounts.register_unconfirmed(new)
            return await check_email_page(request, context, REGISTERED, new.email)
        signed_in = await context.accounts.register(new)
    except SignUpClosedError:
        return closed_sign_up_page(request, 409)
    except AccountExistsError:
        # Another request may have created the first account since this page looked.
        taken = FormState(new.email, email_errors=(EMAIL_TAKEN,), sign_in_offered=True)
        return refused(taken, 422)
    except PasswordHashingUnavailableError:
        logger.warning("Sign-up failed: a password could not be hashed")
        return refused(FormState(new.email, notice=ACCOUNT_NOT_CREATED), 503)
    return await signed_in_response(request, signed_in)


@router.get(LOGIN_PATH)
async def show_login(
    request: Request, context: Context, expired: str = "", retry: str = "", changed: str = ""
) -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    if not await context.accounts.has_accounts():
        return RedirectResponse(SIGN_UP_PATH, status_code=303)
    notice = None
    if changed:
        notice = Notice("Your new password is saved. Sign in with it.")
    elif expired:
        notice = Notice("Your session ended. Sign in again.")
    elif retry:
        notice = Notice("That sign-in page was too old to use. Enter your details again.")
    page = form_page(request, context, "login.html", FormState(notice=notice))
    if SESSION_COOKIE in request.cookies:
        clear_cookie(page, context.settings, SESSION_COOKIE)
    return page


@router.post(LOGIN_PATH)
async def sign_in(
    request: Request, context: Context, form: Annotated[AccessForm, Form()]
) -> Response:
    def refused(state: FormState, status_code: int = 422) -> Response:
        return form_page(request, context, "login.html", state, status_code)

    email_errors = () if form.email.strip() else (MISSING_EMAIL,)
    password_errors = () if form.password.get_secret_value() else ("Enter your password.",)
    if email_errors or password_errors:
        return refused(FormState(form.email, email_errors, password_errors))
    try:
        credentials = parse_credentials(form)
        attempt = await count_attempt(
            request, context, await context.accounts.stored_email(credentials)
        )
    except InvalidCredentialsError:
        return refused(wrong_credentials(form.email))
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, form.email, limit.retry_after_seconds)
    except AttemptLimitsUnavailableError as error:
        logger.warning("Sign-in refused: the attempt could not be counted (%s)", error)
        return refused(FormState(form.email, notice=PASSWORD_NOT_CHECKED), 503)
    check = partial(context.accounts.authenticate, credentials)
    return await enter(request, Entry(form.email, attempt, check, WRONG_CREDENTIALS), refused)


@router.get(SIGN_UP_PATH)
async def show_sign_up(request: Request, context: Context, retry: str = "") -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    if not await context.accounts.sign_up_open():
        return closed_sign_up_page(request)
    notice = Notice("That page was too old to use. Enter your details again.") if retry else None
    state = FormState(notice=notice, sign_in_offered=await context.accounts.has_accounts())
    return form_page(request, context, "signup.html", state)


@router.post(SIGN_UP_PATH)
async def sign_up(
    request: Request, context: Context, form: Annotated[SignUpForm, Form()]
) -> Response:
    if not await context.accounts.sign_up_open():
        return closed_sign_up_page(request, 409)
    has_accounts = await context.accounts.has_accounts()

    def refused(state: FormState, status_code: int = 422) -> Response:
        offered = replace(
            state,
            setup_code=form.setup_code,
            sign_in_offered=state.sign_in_offered or has_accounts,
        )
        return form_page(request, context, "signup.html", offered, status_code)

    new = parse_sign_up(form)
    wrong = FormState(
        form.email,
        email_errors=() if new else (NOT_AN_ADDRESS if form.email.strip() else MISSING_EMAIL,),
        password_errors=new_password_errors(
            new.email if new else form.email.strip(), form.password
        ),
        setup_code_errors=setup_code_errors(context, form.setup_code),
    )
    if new is None or wrong.password_errors or wrong.setup_code_errors:
        return refused(wrong)
    try:
        await context.attempt_limits.count_sign_up(client_host(request))
        if context.settings.confirms_addresses:
            await context.attempt_limits.count_account_email(
                await context.accounts.stored_email(new), client_host(request)
            )
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, form.email, limit.retry_after_seconds)
    except AttemptLimitsUnavailableError as error:
        logger.warning("Sign-up refused: the attempt could not be counted (%s)", error)
        return refused(FormState(form.email, notice=ACCOUNT_NOT_CREATED), 503)
    return await register_and_sign_in(request, context, new, refused)


@router.post(SIGN_OUT_PATH)
async def sign_out(request: Request, context: Context, session: CurrentSession) -> Response:
    response = RedirectResponse(LOGIN_PATH, status_code=303)
    await context.accounts.end_session(session.session.id, alerts_browser(request))
    context.broker.close_session(session.session.id)
    clear_cookie(response, context.settings, SESSION_COOKIE)
    return response
