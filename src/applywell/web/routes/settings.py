import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form, Request
from pydantic import BaseModel, SecretStr
from starlette.responses import RedirectResponse, Response

from applywell import PRODUCT_NAME
from applywell.schemas.accounts import LiveSession
from applywell.schemas.scans import RECIPIENT_MAX_LENGTH
from applywell.services.account_paths import SETTINGS_PATH
from applywell.services.accounts import (
    SessionEndedError,
    UnchangedPasswordError,
    WrongCurrentPasswordError,
)
from applywell.services.password_rules import MIN_NEW_PASSWORD_LENGTH
from applywell.services.passwords import (
    PasswordHashingUnavailableError,
    UnreadablePasswordHashError,
)
from applywell.services.rate_limit import (
    AttemptLimitsUnavailableError,
    TooManyAttemptsError,
)
from applywell.services.scan_permissions import (
    OtherRecipientError,
    allow_scans,
    find_scan_reading,
    forbid_scans,
)
from applywell.services.time_in_words import wait_in_words
from applywell.web.context import AppContext
from applywell.web.cookies import alerts_browser
from applywell.web.dependencies import Context, CurrentSession
from applywell.web.middleware.access import sign_in_required
from applywell.web.new_password import new_password_errors
from applywell.web.own_password import counting_own_password
from applywell.web.settings_answers import (
    OTHER_SESSIONS_PATH,
    PASSWORD_PATH,
    SCANS_OFF_PATH,
    SCANS_PATH,
    Done,
    SettingsNotice,
    notice_of,
    path_after,
    settings_answer,
)
from applywell.web.settings_page import settings_page


@dataclass(frozen=True)
class PasswordErrors:
    current: Sequence[str] = ()
    new: Sequence[str] = ()

    def __bool__(self) -> bool:
        return bool(self.current or self.new)


NO_ERRORS = PasswordErrors()
MISSING_CURRENT = PasswordErrors(current=("Enter your current password.",))
WRONG_CURRENT = PasswordErrors(current=("That is not your current password. Try again.",))
UNCHANGED = PasswordErrors(
    new=("This is your password now. To change it, choose a different one.",)
)
NOT_CHANGED = SettingsNotice(
    "Your password was not changed. Try again in a moment.", status_code=503
)
UNREADABLE = SettingsNotice(
    "Your password cannot be changed, because the saved sign-in details for this account cannot "
    f"be read. Whoever runs {PRODUCT_NAME} needs to repair them.",
    status_code=500,
)

logger = logging.getLogger(__name__)
router = APIRouter()


class PasswordForm(BaseModel):
    current_password: SecretStr = SecretStr("")
    new_password: SecretStr = SecretStr("")


@router.get(SETTINGS_PATH)
async def show_settings(
    request: Request, context: Context, user: CurrentSession, done: str = ""
) -> Response:
    return await settings_page(request, context, user, notice_of(done))


def password_page(
    request: Request,
    user: LiveSession,
    notice: SettingsNotice | None = None,
    errors: PasswordErrors = NO_ERRORS,
) -> Response:
    values = {
        "email": user.account.email,
        "password_errors": errors,
        "min_password_length": MIN_NEW_PASSWORD_LENGTH,
    }
    response = settings_answer(request, "settings_password.html", values, notice)
    if errors:
        response.status_code = 422
    return response


@router.get(PASSWORD_PATH)
async def show_password(request: Request, user: CurrentSession) -> Response:
    return password_page(request, user)


@router.get(OTHER_SESSIONS_PATH)
async def show_other_devices(request: Request, user: CurrentSession) -> Response:
    return settings_answer(request, "settings_devices.html", {})


@router.get(SCANS_PATH)
async def show_scans(
    request: Request, context: Context, user: CurrentSession, done: str = ""
) -> Response:
    scan = await find_scan_reading(
        user.account.id, database=context.database, settings=context.settings
    )
    if scan is None:
        return RedirectResponse(SETTINGS_PATH, status_code=303)
    values = {"scan": scan, "scans_path": SCANS_PATH, "scans_off_path": SCANS_OFF_PATH}
    return settings_answer(request, "settings_scans.html", values, notice_of(done))


def errors_in(form: PasswordForm, email: str) -> PasswordErrors:
    missing = NO_ERRORS if form.current_password.get_secret_value() else MISSING_CURRENT
    return PasswordErrors(missing.current, new_password_errors(email, form.new_password))


def too_many_attempts(retry_after_seconds: float) -> SettingsNotice:
    return SettingsNotice(
        "Your password was not changed: the current password was wrong too many times. "
        f"Try again in {wait_in_words(retry_after_seconds)}.",
        status_code=429,
        retry_after_seconds=retry_after_seconds,
    )


async def problem_changing(
    context: AppContext, user: LiveSession, form: PasswordForm, browser: UUID | None
) -> PasswordErrors | SettingsNotice | None:
    try:
        async with counting_own_password(context, user.account.id):
            await context.accounts.change_password(
                user, form.current_password, form.new_password, browser=browser
            )
    except WrongCurrentPasswordError:
        return WRONG_CURRENT
    except UnchangedPasswordError:
        return UNCHANGED
    except UnreadablePasswordHashError:
        logger.error("A password was not changed: the stored hash is not readable")
        return UNREADABLE
    except PasswordHashingUnavailableError:
        logger.warning("A password was not changed: it could not be hashed")
        return NOT_CHANGED
    return None


@router.post(PASSWORD_PATH)
async def change_password(
    request: Request,
    context: Context,
    user: CurrentSession,
    form: Annotated[PasswordForm, Form()],
) -> Response:
    problem: PasswordErrors | SettingsNotice | None = errors_in(form, user.account.email)
    if not problem:
        try:
            problem = await problem_changing(context, user, form, alerts_browser(request))
        except TooManyAttemptsError as limit:
            problem = too_many_attempts(limit.retry_after_seconds)
        except AttemptLimitsUnavailableError as error:
            logger.warning("A password was not changed: it could not be counted (%s)", error)
            problem = NOT_CHANGED
        except SessionEndedError:
            return sign_in_required(request)
    if isinstance(problem, PasswordErrors):
        return password_page(request, user, errors=problem)
    if problem:
        return password_page(request, user, problem)
    context.broker.close_other_sessions(user.session)
    return RedirectResponse(path_after(Done.PASSWORD), status_code=303)


@router.post(OTHER_SESSIONS_PATH)
async def sign_out_elsewhere(request: Request, context: Context, user: CurrentSession) -> Response:
    try:
        await context.accounts.end_other_sessions(user, browser=alerts_browser(request))
    except SessionEndedError:
        return sign_in_required(request)
    context.broker.close_other_sessions(user.session)
    return RedirectResponse(path_after(Done.SIGNED_OUT), status_code=303)


@router.post(SCANS_PATH)
async def allow_scanned_resumes(
    context: Context,
    user: CurrentSession,
    recipient: Annotated[str, Form(max_length=RECIPIENT_MAX_LENGTH)],
) -> Response:
    try:
        await allow_scans(
            user.account.id, recipient, database=context.database, settings=context.settings
        )
    except OtherRecipientError:
        return RedirectResponse(path_after(Done.SCANS_UNCHANGED), status_code=303)
    return RedirectResponse(path_after(Done.SCANS_ALLOWED), status_code=303)


@router.post(SCANS_OFF_PATH)
async def forbid_scanned_resumes(context: Context, user: CurrentSession) -> Response:
    await forbid_scans(user.account.id, database=context.database)
    return RedirectResponse(path_after(Done.SCANS_FORBIDDEN), status_code=303)


# A failed press leaves its address in the bar, and opening it again has to lead somewhere.
@router.get(SCANS_OFF_PATH)
async def back_to_scans() -> Response:
    return RedirectResponse(SCANS_PATH, status_code=303)
