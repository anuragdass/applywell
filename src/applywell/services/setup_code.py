"""Shows that whoever creates the first account of a public server can also reach the server."""

import base64
import hashlib
import hmac

from pydantic import SecretStr

_CODE_BYTES = 10
_GROUP = 4


def setup_code(secret_key: SecretStr) -> str:
    """Always the same for one SECRET_KEY, so that nothing about it has to be stored."""
    key = secret_key.get_secret_value().encode()
    digest = hmac.digest(key, b"applywell setup code", hashlib.sha256)
    letters = base64.b32encode(digest[:_CODE_BYTES]).decode()
    return "-".join(letters[start : start + _GROUP] for start in range(0, len(letters), _GROUP))


def is_setup_code(typed: str, secret_key: SecretStr) -> bool:
    return hmac.compare_digest(_letters(typed), _letters(setup_code(secret_key)))


def _letters(code: str) -> bytes:
    return "".join(filter(str.isalnum, code.upper())).encode()
