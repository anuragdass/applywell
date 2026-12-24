from collections.abc import Callable
from pathlib import Path

import pytest
import trustme

from applywell.config import Settings
from tests.smtp_server import trust

type Configure = Callable[..., Settings]


@pytest.fixture(scope="session")
def authority() -> trustme.CA:
    return trustme.CA()


@pytest.fixture
def configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, authority: trustme.CA) -> Configure:
    trust(authority, tmp_path, monkeypatch)
    for name in Settings.model_fields:
        if name.startswith("smtp_"):
            monkeypatch.delenv(name.upper(), raising=False)

    def build(**variables: object) -> Settings:
        for name, value in variables.items():
            monkeypatch.setenv(f"SMTP_{name.upper()}", str(value))
        return Settings()

    return build
