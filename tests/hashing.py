from collections.abc import Callable
from typing import Literal

import pytest
from argon2 import PasswordHasher

from applywell.services import passwords


class Watched(PasswordHasher):
    def __init__(self, watch: Callable[[str], None]) -> None:
        super().__init__()
        self._watch = watch

    def hash(self, password: str | bytes, *, salt: bytes | None = None) -> str:
        self._watch("hash")
        return super().hash(password, salt=salt)

    def verify(self, hash: str | bytes, password: str | bytes) -> Literal[True]:
        self._watch("verify")
        return super().verify(hash, password)


def watch_hashing(monkeypatch: pytest.MonkeyPatch, watch: Callable[[str], None]) -> None:
    monkeypatch.setattr(passwords, "_hasher", Watched(watch))
