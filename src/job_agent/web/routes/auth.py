import math
import secrets
from typing import Annotated

from fastapi import APIRouter, Form, Request
from starlette.responses import RedirectResponse, Response

from job_agent.services.passwords import password_matches
from job_agent.web.context import find_user_session
from job_agent.web.cookies import LOGIN_COOKIE, SESSION_COOKIE, clear_cookie, set_cookie
from job_agent.web.dependencies import Context, CurrentSession
from job_agent.web.templating import templates

LOGIN_FORM_SECONDS = 3600
# The browser keeps an expired session this long, so that signing in again can be explained.
EXPIRED_NOTICE_SECONDS = 604_800

router = APIRouter()


def login_page(
    request: Request,
    context: Context,
    *,
    error: str | None = None,
    notice: str | None = None,
    status_code: int = 200,
) -> Response:
    nonce = request.cookies.get(LOGIN_COOKIE) or secrets.token_urlsafe(24)
    response = templates.TemplateResponse(
        request,
        "login.html",
        {"csrf_token": context.signer.csrf_token(nonce), "error": error, "notice": notice},
        status_code=status_code,
    )
    set_cookie(response, context.settings, LOGIN_COOKIE, nonce, LOGIN_FORM_SECONDS)
    return response


@router.get("/login")
async def show_login(
    request: Request, context: Context, expired: str = "", retry: str = ""
) -> Response:
    if find_user_session(request):
        return RedirectResponse("/", status_code=303)
    notice = None
    if expired:
        notice = "Your session ended. Sign in again."
    elif retry:
        notice = "That sign-in page was too old to use. Enter your password again."
    return login_page(request, context, notice=notice)


@router.post("/login")
async def sign_in(
    request: Request, context: Context, password: Annotated[str, Form(max_length=1024)] = ""
) -> Response:
    if not password:
        return login_page(request, context, error="Enter your password.", status_code=422)
    retry_after = context.login_limiter.acquire()
    if retry_after is not None:
        minutes = math.ceil(retry_after / 60)
        unit = "minute" if minutes == 1 else "minutes"
        response = login_page(
            request,
            context,
            error=f"Too many attempts. Try again in {minutes} {unit}.",
            status_code=429,
        )
        response.headers["Retry-After"] = str(math.ceil(retry_after))
        return response
    if not password_matches(password, context.settings.app_password):
        return login_page(
            request, context, error="That password is not right. Try again.", status_code=422
        )
    context.login_limiter.reset()
    token, _ = context.signer.issue()
    response = RedirectResponse("/", status_code=303)
    set_cookie(
        response,
        context.settings,
        SESSION_COOKIE,
        token,
        context.settings.session_lifetime_seconds + EXPIRED_NOTICE_SECONDS,
    )
    clear_cookie(response, context.settings, LOGIN_COOKIE)
    return response


@router.post("/logout")
async def sign_out(context: Context, session: CurrentSession) -> Response:
    context.signer.revoke(session)
    context.broker.close_session(session.id)
    response = RedirectResponse("/login", status_code=303)
    clear_cookie(response, context.settings, SESSION_COOKIE)
    return response
