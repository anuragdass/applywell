"""A push service and the browser behind it, which reads what is sent as a browser would."""

import os
from collections.abc import Callable
from dataclasses import dataclass, field

import http_ece
import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from applywell.schemas.push import PushMessage, PushSubscription, base64url_bytes, base64url_text

ENDPOINT = "https://fcm.googleapis.com/fcm/send/a-secret-capability-0123456789"


def public_point(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)


@dataclass(frozen=True)
class Browser:
    endpoint: str = ENDPOINT
    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    secret: bytes = field(default_factory=lambda: os.urandom(16))

    @property
    def subscription(self) -> PushSubscription:
        return PushSubscription(
            endpoint=self.endpoint,
            p256dh=base64url_text(public_point(self.key)),
            auth=base64url_text(self.secret),
        )

    def read(self, request: httpx2.Request) -> PushMessage:
        clear = http_ece.decrypt(
            request.content, private_key=self.key, auth_secret=self.secret, version="aes128gcm"
        )
        return PushMessage.model_validate_json(clear)


def signed_claims(request: httpx2.Request, server_key: str) -> dict[str, object]:
    scheme, credentials = request.headers["authorization"].split(" ", 1)
    assert scheme == "vapid"
    parts = dict(part.strip().split("=", 1) for part in credentials.split(","))
    assert parts["k"] == server_key
    public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), base64url_bytes(parts["k"])
    )
    claims: dict[str, object] = jwt.decode(
        parts["t"], public, algorithms=["ES256"], audience="https://fcm.googleapis.com"
    )
    return claims


class PushService(httpx2.MockTransport):
    def __init__(self) -> None:
        self.received: list[httpx2.Request] = []
        self.status = 201
        self.headers: dict[str, str] = {}
        self.failure: Callable[[], Exception] | None = None
        self.closed = False
        super().__init__(self._answer)

    async def aclose(self) -> None:
        self.closed = True

    def _answer(self, request: httpx2.Request) -> httpx2.Response:
        self.received.append(request)
        if self.failure:
            raise self.failure()
        return httpx2.Response(self.status, headers=self.headers)
