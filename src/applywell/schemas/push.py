import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from typing import Annotated, Literal

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from pydantic import (
    AfterValidator,
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretBytes,
    TypeAdapter,
    ValidationError,
)

ENDPOINT_MAX_LENGTH = 2048
TITLE_MAX_LENGTH = 80
BODY_MAX_LENGTH = 200
P256_SCALAR_BYTES = 32
P256_POINT_BYTES = 65
AUTH_SECRET_BYTES = 16

# jmt17 is what Chromium hands to builds other than Chrome Stable (push_messaging_constants.cc).
PUSH_SERVICE_HOSTS = "|".join(
    (
        r"fcm\.googleapis\.com",
        r"jmt17\.google\.com",
        r"(?:[a-z0-9-]+\.)?push\.services\.mozilla\.com",
        r"(?:[a-z0-9-]+\.)+push\.apple\.com",
        r"(?:[a-z0-9-]+\.)+notify\.windows\.com",
    )
)
# Matched against the text as written, so that no URL parser can read the address another way.
ENDPOINT_PATTERN = re.compile(rf"https://(?:{PUSH_SERVICE_HOSTS})/[!-\[\]-~]*")
APP_PATH_PATTERN = r"^/([A-Za-z0-9_.~?=&%-][A-Za-z0-9/_.~?=&%-]*)?$"
HTTP_ADDRESS = TypeAdapter(AnyHttpUrl)
BASE64URL_PATTERN = re.compile(r"[A-Za-z0-9_-]+={0,2}")


def base64url_bytes(value: str) -> bytes:
    if not BASE64URL_PATTERN.fullmatch(value):
        raise ValueError("is not base64url text")
    unpadded = value.rstrip("=")
    return urlsafe_b64decode(unpadded + "=" * (-len(unpadded) % 4))


def base64url_text(value: bytes) -> str:
    return urlsafe_b64encode(value).rstrip(b"=").decode()


def require_push_service(endpoint: str) -> str:
    if len(endpoint) > ENDPOINT_MAX_LENGTH or not ENDPOINT_PATTERN.fullmatch(endpoint):
        raise ValueError("is not the address of a known push service")
    # The sending library reads it with this parser, and the parser's error repeats it.
    try:
        HTTP_ADDRESS.validate_python(endpoint)
    except ValidationError:
        raise ValueError("is not an address that can be read") from None
    return endpoint


def require_public_key(value: str) -> str:
    point = base64url_bytes(value)
    if len(point) != P256_POINT_BYTES:
        raise ValueError("is not an uncompressed P-256 point")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    return value


def require_auth_secret(value: str) -> str:
    if len(base64url_bytes(value)) != AUTH_SECRET_BYTES:
        raise ValueError(f"is not {AUTH_SECRET_BYTES} bytes")
    return value


class PushSubscription(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    endpoint: Annotated[str, AfterValidator(require_push_service)] = Field(repr=False)
    p256dh: Annotated[str, AfterValidator(require_public_key)] = Field(repr=False)
    auth: Annotated[str, AfterValidator(require_auth_secret)] = Field(repr=False)


class PushMessage(BaseModel):
    """What the service worker shows, and the page of the app that a press on it opens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1, max_length=TITLE_MAX_LENGTH)
    body: str = Field(min_length=1, max_length=BODY_MAX_LENGTH)
    topic: Literal["test", "applications"]
    """A newer alert on the same topic takes the place of one that is still shown."""
    path: str = Field(pattern=APP_PATH_PATTERN, max_length=ENDPOINT_MAX_LENGTH)


class VapidKeys(BaseModel):
    model_config = ConfigDict(frozen=True)

    private_pem: SecretBytes
    public_pem: bytes
    server_key: str


def vapid_keys(private_key: str) -> VapidKeys:
    scalar = base64url_bytes(private_key)
    if len(scalar) != P256_SCALAR_BYTES:
        raise ValueError(f"is not a {P256_SCALAR_BYTES} byte P-256 private key")
    key = ec.derive_private_key(int.from_bytes(scalar), ec.SECP256R1())
    public = key.public_key()
    return VapidKeys(
        private_pem=SecretBytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        ),
        public_pem=public.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo),
        server_key=base64url_text(
            public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        ),
    )


def new_vapid_private_key() -> str:
    numbers = ec.generate_private_key(ec.SECP256R1()).private_numbers()
    return base64url_text(numbers.private_value.to_bytes(P256_SCALAR_BYTES))
