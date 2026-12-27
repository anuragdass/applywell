import asyncio
from dataclasses import dataclass
from http import HTTPStatus

import httpx2
from webpush import WebPush
from webpush.types import WebPushKeys, WebPushSubscription

from applywell.clients.retry_after import retry_after_seconds
from applywell.schemas.push import PushMessage, PushSubscription, VapidKeys

ACCEPTED = frozenset({HTTPStatus.OK, HTTPStatus.CREATED, HTTPStatus.ACCEPTED})
GONE = frozenset({HTTPStatus.NOT_FOUND, HTTPStatus.GONE})


class PushError(Exception):
    pass


class PushGoneError(PushError):
    pass


class PushRefusedError(PushError):
    pass


class PushLaterError(PushError):
    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class PushSender:
    keys: VapidKeys
    contact_email: str
    timeout_seconds: float


# A transport, not a client: a client logs the address it asks, which here is a secret.
async def send_push(
    transport: httpx2.AsyncBaseTransport,
    subscription: PushSubscription,
    message: PushMessage,
    sender: PushSender,
    *,
    ttl_seconds: int,
) -> None:
    keys = sender.keys
    built = WebPush(keys.private_pem.get_secret_value(), keys.public_pem, ttl=ttl_seconds).get(
        message.model_dump_json().encode(),
        WebPushSubscription(
            endpoint=subscription.endpoint,
            keys=WebPushKeys(auth=subscription.auth, p256dh=subscription.p256dh),
        ),
        subscriber=sender.contact_email,
    )
    request = httpx2.Request(
        "POST",
        subscription.endpoint,
        headers=built.headers,
        content=built.encrypted,
        extensions={"timeout": httpx2.Timeout(sender.timeout_seconds).as_dict()},
    )
    try:
        async with asyncio.timeout(sender.timeout_seconds):
            # The answer's body says nothing that is used, so none of it is read.
            response = await transport.handle_async_request(request)
            await response.aclose()
    # The library's own error names the address, so it is not passed on.
    except TimeoutError, httpx2.TimeoutException:
        raise PushLaterError("the push service did not answer in time") from None
    except httpx2.TransportError:
        raise PushLaterError("the connection to the push service failed") from None
    _require_accepted(response)


def _require_accepted(response: httpx2.Response) -> None:
    status = response.status_code
    if status in ACCEPTED:
        return
    problem = f"the push service answered with status {status}"
    if status in GONE:
        raise PushGoneError(problem)
    if status == HTTPStatus.TOO_MANY_REQUESTS or httpx2.codes.is_server_error(status):
        raise PushLaterError(problem, retry_after_seconds(response.headers.get("Retry-After")))
    raise PushRefusedError(problem)
