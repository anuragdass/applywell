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
from applywell.services.autopilot import read_autopilot_state
from applywell.services.password_rules import MIN_NEW_PASSWORD_LENGTH
from applywell.services.push_alerts import BrowserAlerts
from applywell.web.autopilot_words import summary_of
from applywell.web.context import AppContext
from applywell.web.cookies import (
    ALERTS_COOKIE,
    ALERTS_COOKIE_SECONDS,
    alerts_browser,
    set_cookie,
)
from applywell.web.templating import templates

SETTINGS_PATH: Final = "/settings"
AUTOPILOT_PATH: Final = f"{SETTINGS_PATH}/autopilot"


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
    PASSWORD = "password"  # noqa: S105
    SIGNED_OUT = "signed-out"


DONE_NOTICES = {
    Done.SENT: SettingsNotice(
        "Test alert sent. If it does not appear within a minute, check that your computer and "
        "your browser allow notifications, and that Do Not Disturb is off.",
        tone="info",
    ),
    Done.OFF: SettingsNotice("Alerts are now off in this browser.", tone="info"),
    Done.PASSWORD: SettingsNotice(
        "Your password is changed. You are still signed in here, and signed out everywhere else.",
        tone="info",
    ),
    Done.SIGNED_OUT: SettingsNotice(
        "You are signed out everywhere else. You are still signed in here.", tone="info"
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
            "local_mode": context.settings.debug,
            "notice": notice,
            "email": user.account.email,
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
    set_cookie(response, context.settings, ALERTS_COOKIE, str(browser), ALERTS_COOKIE_SECONDS)
