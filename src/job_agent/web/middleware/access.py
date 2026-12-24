from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from job_agent.web.context import get_context
from job_agent.web.cookies import SESSION_COOKIE, clear_cookie
from job_agent.web.errors import error_response

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOGIN_PATH = "/login"
PUBLIC_PATHS = frozenset({LOGIN_PATH, "/healthz"})
STATIC_PREFIX = "/static/"


def is_same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site") == "same-origin"
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    # A TLS proxy hands requests on as http; secure cookies say the browser is on https.
    secure = get_context(request).settings.session_cookie_secure
    scheme = "https" if secure else request.url.scheme
    return parts.scheme == scheme and parts.netloc.lower() == (
        request.headers.get("host", "").lower()
    )


def sign_in_required(request: Request) -> Response:
    stale = SESSION_COOKIE in request.cookies
    location = "/login?expired=1" if stale else "/login"
    # The cookie stays on a refused stream, or the page behind it could not say the session ended.
    if "text/event-stream" in request.headers.get("accept", ""):
        return PlainTextResponse("Sign in required", status_code=401)
    response: Response
    if "hx-request" in request.headers:
        response = Response(status_code=401, headers={"HX-Redirect": location})
    else:
        response = RedirectResponse(location, status_code=303)
    if stale:
        clear_cookie(response, get_context(request).settings, SESSION_COOKIE)
    return response


class AccessMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        token = request.cookies.get(SESSION_COOKIE)
        request.state.user_session = get_context(request).signer.read(token) if token else None
        if request.method not in SAFE_METHODS and not is_same_origin(request):
            await error_response(request, 403)(scope, receive, send)
            return
        public = request.url.path in PUBLIC_PATHS or request.url.path.startswith(STATIC_PREFIX)
        if not public and request.state.user_session is None:
            await sign_in_required(request)(scope, receive, send)
            return
        await self.app(scope, receive, send)
