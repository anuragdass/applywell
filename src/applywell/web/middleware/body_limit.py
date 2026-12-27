import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from http import HTTPStatus

from starlette.exceptions import HTTPException
from starlette.middleware.body_limit import RequestBodyLimitMiddleware
from starlette.requests import Request
from starlette.routing import compile_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from applywell.services.rate_limit import AttemptLimitsUnavailableError, TooManyAttemptsError
from applywell.web.context import find_user_session, get_context

logger = logging.getLogger(__name__)


class UploadRefusal(StrEnum):
    BUSY = "busy"
    TOO_MANY = "too_many"
    NOT_COUNTED = "not_counted"
    TOO_LARGE = "too_large"
    TOO_SLOW = "too_slow"


REFUSAL_STATUS = {
    UploadRefusal.BUSY: HTTPStatus.SERVICE_UNAVAILABLE,
    UploadRefusal.TOO_MANY: HTTPStatus.TOO_MANY_REQUESTS,
    UploadRefusal.NOT_COUNTED: HTTPStatus.SERVICE_UNAVAILABLE,
    UploadRefusal.TOO_LARGE: HTTPStatus.UNPROCESSABLE_ENTITY,
    # Not 408: a browser takes that for a stale connection and sends the whole file again.
    UploadRefusal.TOO_SLOW: HTTPStatus.UNPROCESSABLE_ENTITY,
}


class UploadRefusedError(HTTPException):
    def __init__(self, refusal: UploadRefusal, retry_after_seconds: float | None = None) -> None:
        super().__init__(status_code=REFUSAL_STATUS[refusal])
        self.refusal = refusal
        self.retry_after_seconds = retry_after_seconds


# A refusal is raised when the route first reads the body, so that the route answers it.
def refusing(error: UploadRefusedError) -> Receive:
    async def refuse() -> Message:
        raise error

    return refuse


def bounded(receive: Receive, max_bytes: int, seconds: float) -> Receive:
    deadline = asyncio.get_running_loop().time() + seconds
    received = 0
    complete = False

    async def receive_in_bounds() -> Message:
        nonlocal received, complete
        if complete:
            return await receive()
        try:
            async with asyncio.timeout_at(deadline):
                message = await receive()
        except TimeoutError:
            raise UploadRefusedError(UploadRefusal.TOO_SLOW) from None
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > max_bytes:
                raise UploadRefusedError(UploadRefusal.TOO_LARGE)
            complete = not message.get("more_body", False)
        return message

    return receive_in_bounds


def declares_more_than(request: Request, max_bytes: int) -> bool:
    value = request.headers.get("content-length", "")
    return value.isascii() and value.isdigit() and int(value) > max_bytes


@dataclass(frozen=True)
class PathLimit:
    """The path as a route names it, parameters included."""

    path: str
    max_bytes: int


@dataclass(frozen=True)
class UploadLimit:
    """One limit, and one count of uploads in hand, for every path that takes the file."""

    paths: frozenset[str]
    max_bytes: int


class BodyLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        max_body_bytes: int,
        upload: UploadLimit,
        long_forms: Sequence[PathLimit],
    ) -> None:
        self.app = app
        self.limited = RequestBodyLimitMiddleware(app, max_body_size=max_body_bytes)
        self.upload = upload
        self.uploads_in_hand = 0
        self.long_forms = tuple(
            (
                compile_path(limit.path)[0],
                RequestBodyLimitMiddleware(app, max_body_size=limit.max_bytes),
            )
            for limit in long_forms
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        posted_to = scope["path"] if scope["type"] == "http" and scope["method"] == "POST" else None
        if posted_to in self.upload.paths:
            await self.take_upload(scope, receive, send)
        else:
            await self.limit_for(posted_to)(scope, receive, send)

    def limit_for(self, posted_to: str | None) -> RequestBodyLimitMiddleware:
        return next(
            (
                limited
                for pattern, limited in self.long_forms
                if posted_to and pattern.match(posted_to)
            ),
            self.limited,
        )

    async def take_upload(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        settings = get_context(request).settings
        if self.uploads_in_hand >= settings.resume_uploads_at_once:
            busy = UploadRefusedError(UploadRefusal.BUSY)
            await self.app(scope, refusing(busy), send)
            return
        self.uploads_in_hand += 1
        try:
            refused = await self.refusal(request)
            incoming = (
                refusing(refused)
                if refused
                else bounded(receive, self.upload.max_bytes, settings.resume_upload_receive_seconds)
            )
            await self.app(scope, incoming, send)
        finally:
            self.uploads_in_hand -= 1

    async def refusal(self, request: Request) -> UploadRefusedError | None:
        user = find_user_session(request)
        if user is None:
            raise RuntimeError("An upload reached the body limit without a session")
        try:
            await get_context(request).attempt_limits.count_resume_reading(user.account.id)
        except TooManyAttemptsError as limit:
            return UploadRefusedError(UploadRefusal.TOO_MANY, limit.retry_after_seconds)
        except AttemptLimitsUnavailableError as error:
            logger.warning("Upload refused: the attempt could not be counted (%s)", error)
            return UploadRefusedError(UploadRefusal.NOT_COUNTED)
        if declares_more_than(request, self.upload.max_bytes):
            return UploadRefusedError(UploadRefusal.TOO_LARGE)
        return None
