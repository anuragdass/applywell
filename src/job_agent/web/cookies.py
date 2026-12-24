from starlette.responses import Response

from job_agent.config import Settings

SESSION_COOKIE = "job_agent_session"
LOGIN_COOKIE = "job_agent_login"


def set_cookie(response: Response, settings: Settings, name: str, value: str, max_age: int) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=settings.session_cookie_secure,
        httponly=True,
        samesite="strict",
    )


def clear_cookie(response: Response, settings: Settings, name: str) -> None:
    response.delete_cookie(
        name, path="/", secure=settings.session_cookie_secure, httponly=True, samesite="strict"
    )
