import asyncio
import time
from dataclasses import dataclass, field
from http import HTTPStatus

import httpx2
from webpush import WebPush
from webpush.types import WebPushKeys, WebPushSubscription

from applywell.clients.retry_after import retry_after_seconds
from applywell.schemas.push import PushMessage, PushSubscription, VapidKeys

ACCEPTED = frozenset({HTTPStatus.OK, HTTPStatus.CREATED, HTTPStatus.ACCEPTED})
SIGNATURE_SECONDS = 3600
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
class _Signature:
    header: str = field(repr=False)
    made_at: float


class PushSignatures:
    """One signature is used for an hour, since Apple refuses senders that sign more often."""

    def __init__(self) -> None:
        self._kept: dict[tuple[str, str, str], _Signature] = {}

    def settled(self, service: tuple[str, str, str], new_header: str) -> str:
        now = time.time()
        self._kept = {
            known: signature
            for known, signature in self._kept.items()
            if 0 <= now - signature.made_at < SIGNATURE_SECONDS
        }
        return self._kept.setdefault(service, _Signature(new_header, now)).header


@dataclass(frozen=True)
class PushSender:
    keys: VapidKeys
    contact_email: str
    timeout_seconds: float
    signatures: PushSignatures = field(default_factory=PushSignatures)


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
    service = (httpx2.URL(subscription.endpoint).host, keys.server_key, sender.contact_email)
    signed = sender.signatures.settled(service, built.headers["authorization"])
    request = httpx2.Request(
        "POST",
        subscription.endpoint,
        headers={**built.headers, "authorization": signed},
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
