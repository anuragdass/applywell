import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal
from uuid import UUID, uuid4

from fastapi import Request
from starlette.responses import Response

from applywell import PRODUCT_NAME
from applywell.schemas.accounts import LiveSession
from applywell.services.account_paths import SETTINGS_PATH
from applywell.services.autopilot import read_autopilot_state
from applywell.services.password_rules import MIN_NEW_PASSWORD_LENGTH
from applywell.services.push_alerts import BrowserAlerts
from applywell.services.scan_permissions import find_scan_reading
from applywell.web.autopilot_words import summary_of
from applywell.web.context import AppContext
from applywell.web.cookies import (
    ALERTS_COOKIE,
    LONGEST_COOKIE_SECONDS,
    alerts_browser,
    set_cookie,
)
from applywell.web.templating import templates

EMAIL_PATH: Final = f"{SETTINGS_PATH}/email"
MAILBOX_PATH: Final = f"{SETTINGS_PATH}/mailbox"
AUTOPILOT_PATH: Final = f"{SETTINGS_PATH}/autopilot"
SCANS_PATH: Final = f"{SETTINGS_PATH}/scans"
SCANS_OFF_PATH: Final = f"{SCANS_PATH}/off"


@dataclass(frozen=True)
class SettingsNotice:
    message: str
    tone: Literal["info", "warning", "danger"] = "danger"
    status_code: int = 200
    retry_after_seconds: float | None = None


@dataclass(frozen=True)
class PasswordErrors:
    current: Sequence[str] = ()
    new: Sequence[str] = ()

    def __bool__(self) -> bool:
        return bool(self.current or self.new)


class Done(StrEnum):
    SENT = "sent"
    OFF = "off"
    BY_EMAIL = "by-email"
    NOT_BY_EMAIL = "not-by-email"
    PASSWORD = "password"  # noqa: S105
    EMAIL = "email"
    MAILBOX = "mailbox"
    NO_MAILBOX = "no-mailbox"
    SIGNED_OUT = "signed-out"
    SCANS_ALLOWED = "scans-allowed"
    SCANS_FORBIDDEN = "scans-forbidden"
    SCANS_UNCHANGED = "scans-unchanged"


DONE_NOTICES = {
    Done.SENT: SettingsNotice(
        "Test alert sent. If it does not appear within a minute, check that your computer and "
        "your browser allow notifications, and that Do Not Disturb is off.",
        tone="info",
    ),
    Done.OFF: SettingsNotice("Alerts are now off in this browser.", tone="info"),
    Done.BY_EMAIL: SettingsNotice(
        "You now get an email when an application needs you.", tone="info"
    ),
    Done.NOT_BY_EMAIL: SettingsNotice("You get no more alerts by email.", tone="info"),
    Done.PASSWORD: SettingsNotice(
        "Your password is changed. You are still signed in here, and signed out everywhere else.",
        tone="info",
    ),
    Done.EMAIL: SettingsNotice(
        "Your email address is changed. Sign in with the new one from now on.", tone="info"
    ),
    Done.MAILBOX: SettingsNotice("Your mailbox is connected.", tone="info"),
    Done.NO_MAILBOX: SettingsNotice(
        "Your mailbox is disconnected, and its app password is deleted.", tone="info"
    ),
    Done.SIGNED_OUT: SettingsNotice(
        "You are signed out everywhere else. You are still signed in here.", tone="info"
    ),
    Done.SCANS_ALLOWED: SettingsNotice(
        "A scanned resume can now be read from pictures. If one could not be read before, "
        "open your resume in your profile and have it read.",
        tone="info",
    ),
    Done.SCANS_FORBIDDEN: SettingsNotice(
        "No more pictures of your resume are sent. What was read before stays in your profile.",
        tone="info",
    ),
    Done.SCANS_UNCHANGED: SettingsNotice(
        "The AI service that reads pictures has changed, so nothing was saved. "
        "It is named here as it is now.",
        tone="warning",
    ),
}
SET_UP_AGAIN = SettingsNotice(
    f"The way {PRODUCT_NAME} sends alerts has changed. Turn alerts on again in this browser.",
    tone="warning",
)


def path_after(done: Done) -> str:
    return f"{SETTINGS_PATH}?done={done}"


def notice_of(done: str) -> SettingsNotice | None:
    return DONE_NOTICES[Done(done)] if done in Done else None


async def settings_page(
    request: Request,
    context: AppContext,
    user: LiveSession,
    notice: SettingsNotice | None = None,
    password_errors: PasswordErrors = PasswordErrors(),
) -> Response:
    # Named before alerts are turned on, so that a lost answer cannot part a browser from its row.
    browser = alerts_browser(request) or uuid4()
    keys = await context.alerts.keys()
    state = (
        await context.alerts.browser_state(user.account.id, keys, browser)
        if keys
        else BrowserAlerts.OFF
    )
    if state is BrowserAlerts.OTHER_KEYS:
        notice = notice or SET_UP_AGAIN
    autopilot = await read_autopilot_state(
        user.account.id, database=context.database, settings=context.settings
    )
    response = templates.TemplateResponse(
        request,
        "settings.html",
        {
            "server_key": keys.server_key if keys else None,
            "alerts_on": state is BrowserAlerts.ON,
            "autopilot": summary_of(autopilot),
            "autopilot_path": AUTOPILOT_PATH,
            "scan": await find_scan_reading(
                user.account.id, database=context.database, settings=context.settings
            ),
            "scans_path": SCANS_PATH,
            "scans_off_path": SCANS_OFF_PATH,
            "email_alerts_offered": context.settings.confirms_addresses,
            "email_alerts_on": await context.alerts.are_emailed(user.account.id),
            "local_mode": context.settings.debug,
            "notice": notice,
            "email": user.account.email,
            "email_path": EMAIL_PATH,
            "mailbox": await context.mailboxes.find(user.account.id),
            "mailbox_path": MAILBOX_PATH,
            "password_errors": password_errors,
            "min_password_length": MIN_NEW_PASSWORD_LENGTH,
        },
        status_code=422 if password_errors else notice.status_code if notice else 200,
    )
    remember_browser(response, context, browser)
    if notice and notice.retry_after_seconds is not None:
        response.headers["Retry-After"] = str(math.ceil(notice.retry_after_seconds))
    return response


def remember_browser(response: Response, context: AppContext, browser: UUID) -> None:
    set_cookie(response, context.settings, ALERTS_COOKIE, str(browser), LONGEST_COOKIE_SECONDS)
