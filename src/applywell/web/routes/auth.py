import logging
import math
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Form, Request
from pydantic import SecretStr, ValidationError
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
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
from applywell.web.context import AppContext, find_user_session
from applywell.web.cookies import LOGIN_COOKIE, SESSION_COOKIE, clear_cookie, set_cookie
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.middleware.access import LOGIN_PATH, SIGN_UP_PATH
from applywell.web.templating import templates

LOGIN_FORM_SECONDS = 3600
# The browser keeps an expired session this long, so that signing in again can be explained.
EXPIRED_NOTICE_SECONDS = 604_800

WRONG_CREDENTIALS = "That email address or password is not right. Try again."
NOT_AN_ADDRESS = "Enter a full email address, such as name@example.com."
MISSING_EMAIL = "Enter your email address."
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
    request: Request, context: AppContext, template: str, email: str, retry_after: float
) -> Response:
    minutes = math.ceil(retry_after / 60)
    unit = "minute" if minutes == 1 else "minutes"
    state = FormState(
        email=email, password_errors=(f"Too many attempts. Try again in {minutes} {unit}.",)
    )
    response = form_page(request, context, template, state, status_code=429)
    response.headers["Retry-After"] = str(math.ceil(retry_after))
    return response


def signed_in_response(context: AppContext, signed_in: SignedIn) -> Response:
    response = RedirectResponse("/", status_code=303)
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


@router.get(LOGIN_PATH)
async def show_login(
    request: Request, context: Context, expired: str = "", retry: str = ""
) -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    if await context.accounts.sign_up_open():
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
    retry_after = context.attempt_limiter.acquire()
    if retry_after is not None:
        return too_many_attempts(request, context, "login.html", form.email, retry_after)
    try:
        signed_in = await context.accounts.authenticate(parse_credentials(form))
    except InvalidCredentialsError:
        return refused(FormState(form.email, password_errors=(WRONG_CREDENTIALS,)))
    except UnreadablePasswordHashError:
        logger.error("Sign-in failed: a stored password hash is not readable")
        return refused(FormState(form.email, notice=UNREADABLE_PASSWORD), 500)
    except PasswordHashingUnavailableError:
        logger.warning("Sign-in failed: a password could not be checked")
        return refused(FormState(form.email, notice=PASSWORD_NOT_CHECKED), 503)
    context.attempt_limiter.reset()
    return signed_in_response(context, signed_in)


@router.get(SIGN_UP_PATH)
async def show_sign_up(request: Request, context: Context, retry: str = "") -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    if not await context.accounts.sign_up_open():
        return closed_sign_up_page(request)
    notice = Notice("That page was too old to use. Enter your details again.") if retry else None
    return form_page(request, context, "signup.html", FormState(notice=notice))


@router.post(SIGN_UP_PATH)
async def sign_up(
    request: Request, context: Context, form: Annotated[AccessForm, Form()]
) -> Response:
    def refused(state: FormState, status_code: int = 422) -> Response:
        return form_page(request, context, "signup.html", state, status_code)

    if not await context.accounts.sign_up_open():
        return closed_sign_up_page(request, 409)
    new = parse_sign_up(form)
    email_errors: tuple[str, ...] = ()
    if not form.email.strip():
        email_errors = (MISSING_EMAIL,)
    elif new is None:
        email_errors = (NOT_AN_ADDRESS,)
    password_errors = new_password_errors(new.email if new else form.email.strip(), form.password)
    if new is None or password_errors:
        return refused(FormState(form.email, email_errors, password_errors))
    retry_after = context.attempt_limiter.acquire()
    if retry_after is not None:
        return too_many_attempts(request, context, "signup.html", form.email, retry_after)
    try:
        signed_in = await context.accounts.register(new)
    except SignUpClosedError:
        return closed_sign_up_page(request, 409)
    except PasswordHashingUnavailableError:
        logger.warning("Sign-up failed: a password could not be hashed")
        return refused(FormState(form.email, notice=ACCOUNT_NOT_CREATED), 503)
    context.attempt_limiter.reset()
    return signed_in_response(context, signed_in)


@router.post("/logout")
async def sign_out(context: Context, session: CurrentSession) -> Response:
    await context.accounts.end_session(session.session.id)
    context.broker.close_session(session.session.id)
    response = RedirectResponse(LOGIN_PATH, status_code=303)
    clear_cookie(response, context.settings, SESSION_COOKIE)
    return response
