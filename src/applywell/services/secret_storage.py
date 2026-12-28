"""Encrypts what a person entrusts to the app and what it has to be able to read again."""

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

type SecretPurpose = Literal["mailbox"]

_KEY_BYTES: Final = 32
_NAME_BYTES: Final = 8
_NONCE_BYTES: Final = 12


class NoEncryptionKeyError(Exception):
    pass


class SecretNotReadableError(Exception):
    """Its key is gone, or it was changed or moved to another account."""


@dataclass(frozen=True, slots=True)
class _Key:
    name: bytes
    """Tells which key a secret was encrypted with, and nothing about the key."""
    cipher: AESGCM

    @classmethod
    def made_from(cls, value: SecretStr) -> _Key:
        derived = HKDF(
            SHA256(), _KEY_BYTES + _NAME_BYTES, salt=None, info=b"applywell stored secrets"
        ).derive(value.get_secret_value().encode())
        return cls(name=derived[_KEY_BYTES:], cipher=AESGCM(derived[:_KEY_BYTES]))


class SecretStorage:
    def __init__(self, keys: Sequence[SecretStr]) -> None:
        self._keys = tuple(map(_Key.made_from, keys))

    @property
    def is_available(self) -> bool:
        return bool(self._keys)

    def seal(self, secret: SecretStr, purpose: SecretPurpose, account_id: UUID) -> bytes:
        """With the first key. The others only read what was sealed before it was added."""
        if not self._keys:
            raise NoEncryptionKeyError
        key = self._keys[0]
        nonce = os.urandom(_NONCE_BYTES)
        text = secret.get_secret_value().encode()
        return key.name + nonce + key.cipher.encrypt(nonce, text, _owner(purpose, account_id))

    def open(self, sealed: bytes, purpose: SecretPurpose, account_id: UUID) -> SecretStr:
        name, rest = sealed[:_NAME_BYTES], sealed[_NAME_BYTES:]
        nonce, text = rest[:_NONCE_BYTES], rest[_NONCE_BYTES:]
        for key in self._keys:
            if key.name != name:
                continue
            try:
                opened = key.cipher.decrypt(nonce, text, _owner(purpose, account_id))
            except InvalidTag, ValueError:
                break
            return SecretStr(opened.decode())
        raise SecretNotReadableError


def _owner(purpose: SecretPurpose, account_id: UUID) -> bytes:
    return f"{purpose}:{account_id}".encode()
