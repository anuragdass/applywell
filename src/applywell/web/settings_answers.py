"""What every page of the settings has in common: its address, and how it says what was done."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal

from fastapi import Request
from starlette.responses import Response

from applywell import PRODUCT_NAME
from applywell.services.account_paths import ALERTS_PATH, SETTINGS_PATH
from applywell.web.templating import templates

EMAIL_PATH: Final = f"{SETTINGS_PATH}/email"
MAILBOX_PATH: Final = f"{SETTINGS_PATH}/mailbox"
AUTOPILOT_PATH: Final = f"{SETTINGS_PATH}/autopilot"
PASSWORD_PATH: Final = f"{SETTINGS_PATH}/password"
OTHER_SESSIONS_PATH: Final = f"{SETTINGS_PATH}/sign-out-elsewhere"
SCANS_PATH: Final = f"{SETTINGS_PATH}/scans"
SCANS_OFF_PATH: Final = f"{SCANS_PATH}/off"


@dataclass(frozen=True)
class SettingsNotice:
    message: str
    tone: Literal["info", "warning", "danger"] = "danger"
    status_code: int = 200
    retry_after_seconds: float | None = None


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


_SHOWN_ON: Final[Mapping[Done, str]] = {
    Done.SENT: ALERTS_PATH,
    Done.OFF: ALERTS_PATH,
    Done.BY_EMAIL: ALERTS_PATH,
    Done.NOT_BY_EMAIL: ALERTS_PATH,
    Done.SCANS_ALLOWED: SCANS_PATH,
    Done.SCANS_FORBIDDEN: SCANS_PATH,
    Done.SCANS_UNCHANGED: SCANS_PATH,
}


def path_after(done: Done) -> str:
    return f"{_SHOWN_ON.get(done, SETTINGS_PATH)}?done={done}"


def notice_of(done: str) -> SettingsNotice | None:
    return DONE_NOTICES[Done(done)] if done in Done else None


def settings_answer(
    request: Request,
    template: str,
    values: Mapping[str, object],
    notice: SettingsNotice | None = None,
) -> Response:
    response = templates.TemplateResponse(
        request,
        template,
        {**values, "notice": notice},
        status_code=notice.status_code if notice else 200,
    )
    if notice and notice.retry_after_seconds is not None:
        response.headers["Retry-After"] = str(math.ceil(notice.retry_after_seconds))
    return response
