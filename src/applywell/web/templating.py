import re
from collections import Counter
from pathlib import Path
from typing import NoReturn

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, StrictUndefined, TemplateRuntimeError
from markupsafe import Markup
from starlette.requests import Request

from applywell import PRODUCT_NAME
from applywell.web.context import find_user_session, get_context
from applywell.web.cookies import alerts_browser
from applywell.web.file_rules import shown_name
from applywell.web.job_cards import company_colour, company_initial

WEB_DIRECTORY = Path(__file__).parent
STATIC_DIRECTORY = WEB_DIRECTORY / "static"
ANSWER_MARGIN_SECONDS = 5
IDENTIFIER = re.compile(r'<[^<>]*\sid="([^"]*)"')


def session_context(request: Request) -> dict[str, str | bool | None]:
    session = find_user_session(request)
    token = get_context(request).csrf.token(str(session.session.id)) if session else None
    return {"session_csrf_token": token, "alerts_known_here": alerts_browser(request) is not None}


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


def distinct_ids(markup: Markup) -> Markup:
    repeated = [name for name, count in Counter(IDENTIFIER.findall(markup)).items() if count > 1]
    if repeated:
        reject(f"A form uses an id twice: {', '.join(repeated)}")
    return markup


environment = Environment(
    loader=FileSystemLoader(WEB_DIRECTORY / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
environment.globals["product_name"] = PRODUCT_NAME
environment.globals["reject"] = reject
environment.filters["distinct_ids"] = distinct_ids
environment.filters["shown_name"] = shown_name
environment.filters["company_colour"] = company_colour
environment.filters["company_initial"] = company_initial
templates = Jinja2Templates(env=environment, context_processors=[session_context, answer_limit])
