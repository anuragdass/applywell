import logging
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from applywell.db.connection import DATABASE_UNAVAILABLE
from applywell.schemas.accounts import LiveSession
from applywell.services.account_paths import FORGOTTEN_PATH, LINK_PATHS, LOGIN_PATH
from applywell.web.context import get_context
from applywell.web.cookies import SESSION_COOKIE, alerts_browser, clear_cookie, session_token
from applywell.web.errors import error_response
from applywell.web.live.outage import until_the_database_returns

logger = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SIGN_UP_PATH = "/signup"
SIGN_OUT_PATH = "/logout"
SERVICE_WORKER_PATH = "/service-worker.js"
NEW_CONFIRMATION_PATH = "/new-confirmation"
ACCESS_PATHS = frozenset(
    {
        LOGIN_PATH,
        SIGN_UP_PATH,
        NEW_CONFIRMATION_PATH,
        FORGOTTEN_PATH,
        *LINK_PATHS.values(),
    }
)
HEALTH_PATH = "/healthz"
GALLERY_PATH = "/gallery"
STATIC_PREFIX = "/static/"
EVENT_STREAM = "text/event-stream"


def is_same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return request.headers.get("sec-fetch-site") == "same-origin"
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    # A TLS proxy hands requests on as http; secure cookies say the browser is on https.
    secure = get_context(request).settings.secure_cookies
    if parts.scheme == "https" and not secure:
        logger.warning(
            "A page opened over https was refused: set SESSION_COOKIE_SECURE=true, or DEBUG=false"
        )
    scheme = "https" if secure else request.url.scheme
    return parts.scheme == scheme and parts.netloc.lower() == (
        request.headers.get("host", "").lower()
    )


def wants_event_stream(request: Request) -> bool:
    return EVENT_STREAM in request.headers.get("accept", "")


def is_from_a_script(request: Request) -> bool:
    """A browser names what it does with an answer, on every page that is safe to sign in on."""
    return request.headers.get("sec-fetch-mode", "navigate") != "navigate"


def sign_in_required(request: Request) -> Response:
    stale = SESSION_COOKIE in request.cookies
    location = f"{LOGIN_PATH}?expired=1" if stale else LOGIN_PATH
    # A page asks for several parts at once, and each answer has to say that the session ended. So
    # the cookie stays until a whole page is asked for.
    if "hx-request" in request.headers:
        return Response(status_code=401, headers={"HX-Redirect": location})
    if wants_event_stream(request) or is_from_a_script(request):
        return PlainTextResponse("Sign in required", status_code=401)
    response = RedirectResponse(location, status_code=303)
    if stale:
        clear_cookie(response, get_context(request).settings, SESSION_COOKIE)
    return response


async def handle_missing_account(request: Request, _: Exception) -> Response:
    # The account was deleted after this request's session was looked up.
    return sign_in_required(request)


def database_unavailable(request: Request) -> Response:
    context = get_context(request)
    # A browser gives up on a stream answered with an error, so during an outage it is held open.
    if wants_event_stream(request) and not context.listener.connected.is_set():
        return StreamingResponse(
            until_the_database_returns(context.broker, context.listener.connected),
            media_type=EVENT_STREAM,
        )
    return error_response(request, 503)


async def find_session(request: Request) -> LiveSession | None:
    token = session_token(request)
    return await get_context(request).accounts.find_session(token) if token else None


def is_public(request: Request) -> bool:
    path = request.url.path
    if path == GALLERY_PATH:
        return get_context(request).settings.debug
    # The browser fetches the worker again long after the session that registered it has ended.
    return path in (HEALTH_PATH, SERVICE_WORKER_PATH) or path.startswith(STATIC_PREFIX)


async def refusal(request: Request) -> Response | None:
    if request.method not in SAFE_METHODS and not is_same_origin(request):
        return error_response(request, 403)
    if is_public(request):
        return None
    try:
        request.state.user_session = await find_session(request)
        if request.url.path in ACCESS_PATHS or request.state.user_session is not None:
            return None
        response = sign_in_required(request)
        # Pressing "Sign out" after the session ran out still means: nothing more in this browser.
        if request.url.path == SIGN_OUT_PATH and (browser := alerts_browser(request)):
            await get_context(request).alerts.forget_browser(browser)
    except DATABASE_UNAVAILABLE:
        return database_unavailable(request)
    return response


class AccessMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        response = await refusal(Request(scope))
        await (response or self.app)(scope, receive, send)
