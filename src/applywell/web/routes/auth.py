import logging
import math
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Annotated, Literal

from fastapi import APIRouter, Form, Request
from pydantic import SecretStr, ValidationError
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.db.accounts import AccountExistsError
from applywell.schemas.accounts import (
    AccessForm,
    Credentials,
    PasswordProblem,
    SignedIn,
    SignUp,
)
from applywell.services.accounts import InvalidCredentialsError, SignUpClosedError
from applywell.services.password_rules import (
    MIN_NEW_PASSWORD_LENGTH,
    WeakPasswordError,
    check_new_password,
)
from applywell.services.passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import (
    Attempt,
    AttemptLimitsUnavailableError,
    TooManyAttemptsError,
)
from applywell.web.context import AppContext, find_user_session, get_context
from applywell.web.cookies import (
    LOGIN_COOKIE,
    SESSION_COOKIE,
    alerts_browser,
    clear_cookie,
    set_cookie,
)
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.middleware.access import LOGIN_PATH, SIGN_OUT_PATH, SIGN_UP_PATH
from applywell.web.templating import templates
from applywell.web.waiting import wait_in_words

LOGIN_FORM_SECONDS = 3600
# The browser keeps an expired session this long, so that signing in again can be explained.
EXPIRED_NOTICE_SECONDS = 604_800

WRONG_CREDENTIALS = "That email address or password is not right. Try again."
NOT_AN_ADDRESS = "Enter a full email address, such as name@example.com."
MISSING_EMAIL = "Enter your email address."
EMAIL_TAKEN = "An account with this email address already exists. Sign in instead."
PASSWORD_PROBLEM_MESSAGES = {
    PasswordProblem.TOO_SHORT: f"Use at least {MIN_NEW_PASSWORD_LENGTH} characters.",
    PasswordProblem.TOO_LONG: f"Use no more than {MAX_PASSWORD_LENGTH} characters.",
    PasswordProblem.COMMON: "This password is too easy to guess. Choose a different one.",
    PasswordProblem.MATCHES_EMAIL: "Do not build the password from your email address.",
}

logger = logging.getLogger(__name__)
router = APIRouter()


@dataclass(frozen=True)
class Notice:
    message: str
    tone: Literal["info", "danger"] = "info"
    title: str | None = None


@dataclass(frozen=True)
class FormState:
    email: str = ""
    email_errors: Sequence[str] = ()
    password_errors: Sequence[str] = ()
    notice: Notice | None = None
    sign_in_offered: bool = False


UNREADABLE_PASSWORD = Notice(
    "The saved sign-in details for this account cannot be read. "
    f"Whoever runs {PRODUCT_NAME} needs to repair them.",
    tone="danger",
    title="Sign-in is not working",
)
PASSWORD_NOT_CHECKED = Notice(
    "Your password could not be checked just now. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)
ACCOUNT_NOT_CREATED = Notice(
    "Your account was not created. Try again in a moment.",
    tone="danger",
    title=f"{PRODUCT_NAME} is busy",
)


def form_page(
    request: Request,
    context: AppContext,
    template: str,
    state: FormState,
    status_code: int = 200,
) -> Response:
    nonce = request.cookies.get(LOGIN_COOKIE) or secrets.token_urlsafe(24)
    response = templates.TemplateResponse(
        request,
        template,
        {
            "csrf_token": context.csrf.token(nonce),
            "form": state,
            "closed": False,
            "sign_up_offered": context.settings.open_sign_up,
            "min_password_length": MIN_NEW_PASSWORD_LENGTH,
        },
        status_code=status_code,
    )
    set_cookie(response, context.settings, LOGIN_COOKIE, nonce, LOGIN_FORM_SECONDS)
    return response


def closed_sign_up_page(request: Request, status_code: int = 200) -> Response:
    return templates.TemplateResponse(
        request, "signup.html", {"closed": True}, status_code=status_code
    )


def too_many_attempts(
    refused: Callable[[FormState, int], Response], email: str, retry_after: float
) -> Response:
    state = FormState(
        email=email,
        password_errors=(f"Too many attempts. Try again in {wait_in_words(retry_after)}.",),
    )
    response = refused(state, 429)
    response.headers["Retry-After"] = str(math.ceil(retry_after))
    return response


def wrong_credentials(email: str) -> FormState:
    return FormState(email, password_errors=(WRONG_CREDENTIALS,))


def client_host(request: Request) -> str | None:
    return request.client.host if request.client else None


async def signed_in_response(request: Request, signed_in: SignedIn) -> Response:
    context = get_context(request)
    response = RedirectResponse("/setup", status_code=303)
    # Another account's alerts must not go on arriving in a browser that this one now uses.
    if browser := alerts_browser(request):
        await context.alerts.forget_other_accounts(browser, signed_in.account.id)
    set_cookie(
        response,
        context.settings,
        SESSION_COOKIE,
        signed_in.token.get_secret_value(),
        context.settings.session_lifetime_seconds + EXPIRED_NOTICE_SECONDS,
    )
    clear_cookie(response, context.settings, LOGIN_COOKIE)
    return response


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


def new_password_errors(email: str, password: SecretStr) -> tuple[str, ...]:
    if not password.get_secret_value():
        return ("Choose a password.",)
    try:
        check_new_password(email, password)
    except WeakPasswordError as error:
        return tuple(PASSWORD_PROBLEM_MESSAGES[problem] for problem in error.problems)
    return ()


async def register_and_sign_in(
    request: Request,
    context: AppContext,
    new: SignUp,
    refused: Callable[[FormState, int], Response],
) -> Response:
    try:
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


async def authenticate_and_sign_in(
    request: Request,
    form: AccessForm,
    credentials: Credentials,
    attempt: Attempt,
    refused: Callable[[FormState, int], Response],
) -> Response:
    context = get_context(request)
    try:
        signed_in = await context.accounts.authenticate(credentials)
    except InvalidCredentialsError:
        return refused(wrong_credentials(form.email), 422)
    except UnreadablePasswordHashError:
        logger.error("Sign-in failed: a stored password hash is not readable")
        return refused(FormState(form.email, notice=UNREADABLE_PASSWORD), 500)
    except PasswordHashingUnavailableError:
        logger.warning("Sign-in failed: a password could not be checked")
        try:
            await context.attempt_limits.withdraw(attempt)
        except AttemptLimitsUnavailableError as error:
            logger.warning("An unchecked sign-in stays counted (%s)", error)
        return refused(FormState(form.email, notice=PASSWORD_NOT_CHECKED), 503)
    try:
        await context.attempt_limits.forgive(attempt)
    except AttemptLimitsUnavailableError as error:
        # The session exists by now, and a count that stays only limits sooner.
        logger.warning("A successful sign-in stays counted (%s)", error)
    return await signed_in_response(request, signed_in)


@router.get(LOGIN_PATH)
async def show_login(
    request: Request, context: Context, expired: str = "", retry: str = ""
) -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    if not await context.accounts.has_accounts():
        return RedirectResponse(SIGN_UP_PATH, status_code=303)
    notice = None
    if expired:
        notice = Notice("Your session ended. Sign in again.")
    elif retry:
        notice = Notice("That sign-in page was too old to use. Enter your details again.")
    return form_page(request, context, "login.html", FormState(notice=notice))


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
        attempt = await context.attempt_limits.count_sign_in(
            await context.accounts.stored_email(credentials), client_host(request)
        )
    except InvalidCredentialsError:
        return refused(wrong_credentials(form.email))
    except TooManyAttemptsError as limit:
        return too_many_attempts(refused, form.email, limit.retry_after_seconds)
    except AttemptLimitsUnavailableError as error:
        logger.warning("Sign-in refused: the attempt could not be counted (%s)", error)
        return refused(FormState(form.email, notice=PASSWORD_NOT_CHECKED), 503)
    return await authenticate_and_sign_in(request, form, credentials, attempt, refused)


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
    request: Request, context: Context, form: Annotated[AccessForm, Form()]
) -> Response:
    if not await context.accounts.sign_up_open():
        return closed_sign_up_page(request, 409)
    has_accounts = await context.accounts.has_accounts()

    def refused(state: FormState, status_code: int = 422) -> Response:
        offered = replace(state, sign_in_offered=state.sign_in_offered or has_accounts)
        return form_page(request, context, "signup.html", offered, status_code)

    new = parse_sign_up(form)
    email_errors: tuple[str, ...] = ()
    if not form.email.strip():
        email_errors = (MISSING_EMAIL,)
    elif new is None:
        email_errors = (NOT_AN_ADDRESS,)
    password_errors = new_password_errors(new.email if new else form.email.strip(), form.password)
    if new is None or password_errors:
        return refused(FormState(form.email, email_errors, password_errors))
    try:
        await context.attempt_limits.count_sign_up(client_host(request))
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
