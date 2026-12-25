from pathlib import Path
from typing import NoReturn

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateRuntimeError
from starlette.requests import Request

from applywell import PRODUCT_NAME
from applywell.web.context import find_user_session, get_context

WEB_DIRECTORY = Path(__file__).parent
STATIC_DIRECTORY = WEB_DIRECTORY / "static"
ANSWER_MARGIN_SECONDS = 5


def session_context(request: Request) -> dict[str, str | None]:
    session = find_user_session(request)
    token = get_context(request).csrf.token(str(session.session.id)) if session else None
    return {"session_csrf_token": token}


def answer_limit(request: Request) -> dict[str, int]:
    settings = get_context(request).settings
    longest_answer = (
        settings.db_pool_timeout_seconds
        + settings.db_connect_timeout_seconds
        + settings.db_statement_timeout_seconds
    )
    return {"answer_limit_ms": round((longest_answer + ANSWER_MARGIN_SECONDS) * 1000)}


def reject(message: str) -> NoReturn:
    raise TemplateRuntimeError(message)


environment = Environment(
    loader=FileSystemLoader(WEB_DIRECTORY / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
environment.globals["product_name"] = PRODUCT_NAME
environment.globals["reject"] = reject
templates = Jinja2Templates(env=environment, context_processors=[session_context, answer_limit])
