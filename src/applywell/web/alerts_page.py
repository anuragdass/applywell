"""The page where alerts are turned on for this browser, and by email."""

from uuid import UUID, uuid4

from fastapi import Request
from starlette.responses import Response

from applywell.schemas.accounts import LiveSession
from applywell.services.push_alerts import BrowserAlerts
from applywell.web.context import AppContext
from applywell.web.cookies import (
    ALERTS_COOKIE,
    LONGEST_COOKIE_SECONDS,
    alerts_browser,
    set_cookie,
)
from applywell.web.settings_answers import SET_UP_AGAIN, SettingsNotice, settings_answer


async def alerts_page(
    request: Request, context: AppContext, user: LiveSession, notice: SettingsNotice | None = None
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
    values = {
        "server_key": keys.server_key if keys else None,
        "alerts_on": state is BrowserAlerts.ON,
        "email_alerts_offered": context.settings.confirms_addresses,
        "email_alerts_on": await context.alerts.are_emailed(user.account.id),
        "local_mode": context.settings.debug,
        "email": user.account.email,
    }
    response = settings_answer(request, "alerts.html", values, notice)
    remember_browser(response, context, browser)
    return response


def remember_browser(response: Response, context: AppContext, browser: UUID) -> None:
    set_cookie(response, context.settings, ALERTS_COOKIE, str(browser), LONGEST_COOKIE_SECONDS)
