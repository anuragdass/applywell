from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from starlette.requests import Request

from job_agent import PRODUCT_NAME
from job_agent.web.context import find_user_session, get_context

WEB_DIRECTORY = Path(__file__).parent
STATIC_DIRECTORY = WEB_DIRECTORY / "static"


def session_context(request: Request) -> dict[str, str | None]:
    session = find_user_session(request)
    token = get_context(request).signer.csrf_token(session.id) if session else None
    return {"session_csrf_token": token}


environment = Environment(
    loader=FileSystemLoader(WEB_DIRECTORY / "templates"),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
environment.globals["product_name"] = PRODUCT_NAME
templates = Jinja2Templates(env=environment, context_processors=[session_context])
