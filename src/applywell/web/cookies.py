from uuid import UUID

from pydantic import SecretStr
from starlette.requests import HTTPConnection
from starlette.responses import Response

from applywell.config import Settings

SESSION_COOKIE = "applywell_session"
LOGIN_COOKIE = "applywell_login"
# Names the push subscription of this browser, so that signing out can remove it without a script.
ALERTS_COOKIE = "applywell_alerts"
# Shows that this browser signed in to an account before.
DEVICE_COOKIE = "applywell_device"
# The longest a browser keeps a cookie.
LONGEST_COOKIE_SECONDS = 34_560_000


def session_token(connection: HTTPConnection) -> SecretStr | None:
    token = connection.cookies.get(SESSION_COOKIE)
    return SecretStr(token) if token else None


def alerts_browser(connection: HTTPConnection) -> UUID | None:
    try:
        return UUID(connection.cookies.get(ALERTS_COOKIE, ""))
    except ValueError:
        return None


def set_cookie(response: Response, settings: Settings, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=settings.secure_cookies,
        httponly=True,
        samesite="strict",
    )


def clear_cookie(response: Response, settings: Settings, name: str) -> None:
    response.delete_cookie(
        name, path="/", secure=settings.secure_cookies, httponly=True, samesite="strict"
    )
