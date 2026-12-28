"""What the forms share that are used before a person is signed in."""

import math
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import SecretStr, ValidationError
from starlette.requests import Request
from starlette.responses import Response

from applywell.schemas.accounts import AccountEmail, SignUp
from applywell.services.password_rules import MIN_NEW_PASSWORD_LENGTH
from applywell.services.time_in_words import wait_in_words
from applywell.web.context import AppContext
from applywell.web.cookies import LOGIN_COOKIE, set_cookie
from applywell.web.templating import templates

LOGIN_FORM_SECONDS = 3600
MISSING_EMAIL = "Enter your email address."
NOT_AN_ADDRESS = "Enter a full email address, such as name@example.com."


@dataclass(frozen=True)
class Notice:
    message: str
    tone: Literal["info", "danger"] = "info"
    title: str | None = None


@dataclass(frozen=True)
class FormState:
    email: str = ""
    email_errors: Sequence[str] = ()
    password_errors: Sequence[str] = ()
    setup_code: str = ""
    setup_code_errors: Sequence[str] = ()
    notice: Notice | None = None
    sign_in_offered: bool = False


def form_page(
    request: Request,
    context: AppContext,
    template: str,
    state: FormState,
    status_code: int = 200,
    **more: object,
) -> Response:
    nonce = request.cookies.get(LOGIN_COOKIE) or secrets.token_urlsafe(24)
    response = templates.TemplateResponse(
        request,
        template,
        {
            "csrf_token": context.csrf.token(nonce),
            "form": state,
            "closed": False,
            "sign_up_offered": context.settings.open_sign_up,
            "needs_setup_code": context.settings.needs_setup_code,
            "min_password_length": MIN_NEW_PASSWORD_LENGTH,
            **more,
        },
        status_code=status_code,
    )
    set_cookie(response, context.settings, LOGIN_COOKIE, nonce, LOGIN_FORM_SECONDS)
    return response


def too_many_attempts(
    refused: Callable[[FormState, int], Response],
    email: str,
    retry_after: float,
    *,
    has_password: bool = True,
) -> Response:
    errors = (f"Too many attempts. Try again in {wait_in_words(retry_after)}.",)
    state = (
        FormState(email, password_errors=errors)
        if has_password
        else FormState(email, email_errors=errors)
    )
    response = refused(state, 429)
    response.headers["Retry-After"] = str(math.ceil(retry_after))
    return response


def read_address(typed: str) -> AccountEmail | None:
    try:
        return SignUp(email=typed, password=SecretStr(""))
    except ValidationError:
        return None


def client_host(request: Request) -> str | None:
    return request.client.host if request.client else None
