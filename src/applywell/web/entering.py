"""Lets a person in whose password is right, by the sign-in page or by a link from an email."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.schemas.accounts import SignedIn
from applywell.services.accounts import AddressNotConfirmedError, InvalidCredentialsError
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import Attempt, AttemptLimitsUnavailableError
from applywell.web.access_forms import FormState, Notice, client_host
from applywell.web.check_email import NOT_CONFIRMED, check_email_page
from applywell.web.context import AppContext, get_context
from applywell.web.cookies import (
    DEVICE_COOKIE,
    LOGIN_COOKIE,
    LONGEST_COOKIE_SECONDS,
    SESSION_COOKIE,
    alerts_browser,
    clear_cookie,
    set_cookie,
)

# The browser keeps an expired session this long, so that signing in again can be explained.
EXPIRED_NOTICE_SECONDS = 604_800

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

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    email: str
    attempt: Attempt
    check: Callable[[], Awaitable[SignedIn]]
    wrong_password: str


async def enter(
    request: Request, entry: Entry, refused: Callable[[FormState, int], Response]
) -> Response:
    context = get_context(request)
    try:
        signed_in = await entry.check()
    except InvalidCredentialsError:
        return refused(FormState(entry.email, password_errors=(entry.wrong_password,)), 422)
    except AddressNotConfirmedError:
        await forgive(context, entry.attempt)
        return await check_email_page(request, context, NOT_CONFIRMED, entry.email)
    except UnreadablePasswordHashError:
        logger.error("Sign-in failed: a stored password hash is not readable")
        return refused(FormState(entry.email, notice=UNREADABLE_PASSWORD), 500)
    except PasswordHashingUnavailableError:
        logger.warning("Sign-in failed: a password could not be checked")
        try:
            await context.attempt_limits.withdraw(entry.attempt)
        except AttemptLimitsUnavailableError as error:
            logger.warning("An unchecked sign-in stays counted (%s)", error)
        return refused(FormState(entry.email, notice=PASSWORD_NOT_CHECKED), 503)
    await forgive(context, entry.attempt)
    return await signed_in_response(request, signed_in)


async def count_attempt(request: Request, context: AppContext, email: str) -> Attempt:
    mark = request.cookies.get(DEVICE_COOKIE, "")
    return await context.attempt_limits.count_sign_in(
        email, client_host(request), known_device=context.known_devices.name(email, mark)
    )


async def forgive(context: AppContext, attempt: Attempt) -> None:
    try:
        await context.attempt_limits.forgive(attempt)
    except AttemptLimitsUnavailableError as error:
        # The password was right by now, and a count that stays only limits sooner.
        logger.warning("A successful sign-in stays counted (%s)", error)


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
    set_cookie(
        response,
        context.settings,
        DEVICE_COOKIE,
        context.known_devices.mark(signed_in.account.email),
        LONGEST_COOKIE_SECONDS,
    )
    clear_cookie(response, context.settings, LOGIN_COOKIE)
    return response
