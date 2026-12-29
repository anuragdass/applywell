"""The settings as a short list. Each row says how things stand and leads to its own page."""

from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field

from fastapi import Request
from starlette.responses import Response

from applywell.schemas.accounts import LiveSession
from applywell.schemas.scans import ScanReading
from applywell.services.account_paths import ALERTS_PATH
from applywell.services.autopilot import read_autopilot_state
from applywell.services.push_alerts import BrowserAlerts
from applywell.services.scan_permissions import find_scan_reading
from applywell.web.autopilot_words import state_of_autopilot
from applywell.web.context import AppContext
from applywell.web.cookies import alerts_browser
from applywell.web.settings_answers import (
    AUTOPILOT_PATH,
    EMAIL_PATH,
    MAILBOX_PATH,
    OTHER_SESSIONS_PATH,
    PASSWORD_PATH,
    SCANS_PATH,
    SettingsNotice,
    settings_answer,
)


@dataclass(frozen=True)
class SettingRow:
    name: str
    path: str
    now: str = field(repr=False)
    """How it stands, in words."""
    if_blocked: str | None = None
    """What it says instead in a browser that does not allow alerts, as only it knows."""


@dataclass(frozen=True)
class SettingGroup:
    key: str
    title: str
    rows: tuple[SettingRow, ...]


async def settings_page(
    request: Request, context: AppContext, user: LiveSession, notice: SettingsNotice | None = None
) -> Response:
    account = (
        SettingRow("Email address", EMAIL_PATH, user.account.email),
        SettingRow("Password", PASSWORD_PATH, "Change the password you sign in with"),
        SettingRow("Other devices", OTHER_SESSIONS_PATH, "Sign out everywhere except here"),
    )
    groups = (
        SettingGroup(
            "applying",
            "Applying",
            (
                *[row async for row in _about_applying(context, user)],
                await _alerts(request, context, user),
            ),
        ),
        SettingGroup("account", "Your account", account),
    )
    return settings_answer(request, "settings.html", {"groups": groups}, notice)


async def _about_applying(context: AppContext, user: LiveSession) -> AsyncIterator[SettingRow]:
    account_id, database, settings = user.account.id, context.database, context.settings
    autopilot = await read_autopilot_state(account_id, database=database, settings=settings)
    yield SettingRow("Autopilot", AUTOPILOT_PATH, state_of_autopilot(autopilot))
    yield SettingRow("Emails to recruiters", MAILBOX_PATH, await _mailbox(context, user))
    scan = await find_scan_reading(account_id, database=database, settings=settings)
    if scan:
        yield SettingRow("Scanned resumes", SCANS_PATH, _scans(scan))


async def _mailbox(context: AppContext, user: LiveSession) -> str:
    mailbox = await context.mailboxes.find(user.account.id)
    if mailbox is None:
        return "Your mailbox is not connected"
    if not await context.mailboxes.is_usable(user.account.id):
        return "Enter the app password of your mailbox again"
    return (
        "Sent without asking you" if mailbox.sends_automatically else "Sent after you read each one"
    )


def _scans(scan: ScanReading) -> str:
    return (
        f"Pictures of the pages go to {scan.recipient}"
        if scan.allowed
        else "Not read, because no pictures may be sent"
    )


async def _alerts(request: Request, context: AppContext, user: LiveSession) -> SettingRow:
    keys, browser = await context.alerts.keys(), alerts_browser(request)
    state = BrowserAlerts.OFF
    if keys and browser:
        state = await context.alerts.browser_state(user.account.id, keys, browser)
    by_email = await context.alerts.are_emailed(user.account.id)
    if state is BrowserAlerts.OTHER_KEYS:
        now = "Turn them on again in this browser"
    else:
        ways = " and ".join(_ways(in_this_browser=state is BrowserAlerts.ON, by_email=by_email))
        now = f"On {ways}" if ways else "Off"
    blocked = "Blocked in this browser"
    return SettingRow(
        "Alerts", ALERTS_PATH, now, f"On by email. {blocked}" if by_email else blocked
    )


def _ways(*, in_this_browser: bool, by_email: bool) -> Iterator[str]:
    if in_this_browser:
        yield "in this browser"
    if by_email:
        yield "by email"
