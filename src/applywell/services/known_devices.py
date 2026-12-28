"""Tells a browser that signed in to an account before from one that only guesses."""

import hashlib
import secrets

from itsdangerous import BadSignature, Signer
from pydantic import SecretStr

_NAME_BYTES = 16


class KnownDevices:
    def __init__(self, secret_key: SecretStr) -> None:
        self._secret_key = secret_key.get_secret_value()

    def mark(self, email: str) -> str:
        """For the browser to keep. It says nothing about the account it is for."""
        return self._signer(email).sign(secrets.token_urlsafe(_NAME_BYTES)).decode()

    def name(self, email: str, mark: str) -> str | None:
        """What to call the browser, if it has signed in to this account before."""
        try:
            return self._signer(email).unsign(mark.encode(errors="replace")).decode()
        except BadSignature:
            return None

    def _signer(self, email: str) -> Signer:
        return Signer(
            self._secret_key,
            salt=f"known-device:{email}",
            key_derivation="hmac",
            digest_method=hashlib.sha256,
        )
