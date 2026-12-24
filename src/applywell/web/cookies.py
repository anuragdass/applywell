from pydantic import SecretStr
from starlette.requests import HTTPConnection
from starlette.responses import Response

from applywell.config import Settings

SESSION_COOKIE = "applywell_session"
LOGIN_COOKIE = "applywell_login"


def session_token(connection: HTTPConnection) -> SecretStr | None:
    token = connection.cookies.get(SESSION_COOKIE)
    return SecretStr(token) if token else None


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
