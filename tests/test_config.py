import re

import pytest

from applywell.config import ConfigurationError, Settings, load_settings
from tests.conftest import ROOT

VALID = {
    "POSTGRES_USER": "applywell",
    "POSTGRES_PASSWORD": "a-real-database-password",
    "POSTGRES_DB": "applywell",
    "REDIS_PASSWORD": "a-real-redis-password",
    "APP_PASSWORD": "a-real-app-password",
    "SECRET_KEY": "a-real-secret-key-of-sufficient-length",
}
REQUIRED = tuple(VALID)
PUBLIC_HOST = "applywell.example.com"
NUMERIC = tuple(
    name.upper()
    for name, field in Settings.model_fields.items()
    if field.annotation in (int, float)
)


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in VALID.items():
        monkeypatch.setenv(name, value)


def test_valid_environment_loads_with_documented_defaults() -> None:
    settings = load_settings()

    assert settings.allowed_hosts == ("localhost", "127.0.0.1")
    assert settings.session_cookie_secure is False
    assert "a-real" not in repr(settings)


@pytest.mark.parametrize("name", REQUIRED)
@pytest.mark.parametrize("value", [None, ""])
def test_missing_setting_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=f"{name}: Field required"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("POSTGRES_PASSWORD", "short-pw"),
        ("REDIS_PASSWORD", "short-pw"),
        ("REDIS_PASSWORD", 'has"quote-and-more'),
        ("APP_PASSWORD", "short-pw"),
        ("SECRET_KEY", "too-short-to-be-a-key"),
        ("APP_PASSWORD", "change-me-app-password"),
        ("SECRET_KEY", "CHANGE-ME-secret-key-of-at-least-32-characters"),
        ("APP_PASSWORD", " " * 12),
        ("APP_PASSWORD", "  change-me-app-password"),
        ("POSTGRES_PASSWORD", " " * 12),
        ("SECRET_KEY", "a-key-with-a-trailing-space-of-enough-length "),
    ],
)
def test_weak_value_is_refused_without_being_echoed(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert name in str(raised.value)
    assert not value.strip() or value not in str(raised.value)


def test_every_placeholder_in_the_example_file_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    example = (ROOT / ".env.example").read_text()
    placeholders = dict(re.findall(r"^([A-Z_]+)='(change-me[^']*)'$", example, re.MULTILINE))
    for name, value in placeholders.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert set(placeholders) == {
        "POSTGRES_PASSWORD",
        "REDIS_PASSWORD",
        "APP_PASSWORD",
        "SECRET_KEY",
    }
    for name in placeholders:
        assert name in str(raised.value)


def test_example_file_lists_every_setting() -> None:
    example = (ROOT / ".env.example").read_text()
    listed = set(re.findall(r"^(?:# )?([A-Z_]+)=", example, re.MULTILINE))

    assert listed == {name.upper() for name in Settings.model_fields} | {"WEB_PORT"}


def test_allowed_hosts_are_comma_separated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost, host.docker.internal")

    assert load_settings().allowed_hosts == ("localhost", "host.docker.internal")


@pytest.mark.parametrize(
    "host",
    [
        "https://apply.example.test",
        "a.example.com:443",
        "a.example.com/",
        "a.example.com/app",
        "a example.com",
        "a.example.com.",
        ".example.com",
        "a..example.com",
        "user@example.com",
        "b\u00fccher.example",
        "::1",
        "2001:db8::1",
        "[::1]:8080",
        "[0:0:0:0:0:0:0:1]",
        "[::ffff:192.0.2.1]",
        "[fe80::1%en0]",
        "[not-an-address]",
        "256.0.0.1",
        "127.1",
    ],
)
def test_a_host_that_can_never_match_is_refused(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", f"{PUBLIC_HOST},{host}")

    with pytest.raises(ConfigurationError, match=r"ALLOWED_HOSTS: write only the name"):
        load_settings()


@pytest.mark.parametrize(
    "host",
    [
        "Apply.Example.COM",
        "intranet",
        "my_service",
        "xn--bcher-kva.example",
        "192.168.1.10",
        "[2001:db8::1]",
        "[2001:DB8::1]",
    ],
)
def test_a_host_name_or_address_is_accepted(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", host)

    assert load_settings().allowed_hosts == (host,)


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("SESSION_COOKIE_SECURE", "garbage", "use true or false"),
        ("APP_PASSWORD", "short", "use at least 12 characters"),
        ("SECRET_KEY", "short", "use at least 32 characters"),
        ("APP_PASSWORD", "change-me-app-password", "replace the placeholder with your own value"),
    ],
)
def test_a_problem_is_worded_for_the_person_fixing_it(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, problem: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert str(raised.value) == f"Invalid configuration:\n  {name}: {problem}"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ALLOWED_HOSTS", "*"),
        ("HEARTBEAT_TIMEOUT_SECONDS", "1"),
        ("TASK_SOFT_TIME_LIMIT_SECONDS", "90"),
        ("TASK_DEADLINE_SECONDS", "30"),
        ("LISTENER_BACKOFF_INITIAL_SECONDS", "20"),
        ("WORKER_SOFT_SHUTDOWN_SECONDS", "20"),
        ("WORKER_SOFT_SHUTDOWN_SECONDS", "500"),
        ("DB_STATEMENT_TIMEOUT_SECONDS", "0.0001"),
        ("DB_STATEMENT_TIMEOUT_SECONDS", "inf"),
        ("DB_STATEMENT_TIMEOUT_SECONDS", "9999999999"),
        ("BROKER_VISIBILITY_TIMEOUT_SECONDS", "40"),
    ],
)
def test_inconsistent_setting_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=name):
        load_settings()


@pytest.mark.parametrize("name", NUMERIC)
@pytest.mark.parametrize("value", ["-1", "inf", "nan", "9999999999"])
def test_a_number_out_of_range_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=f"{name}: "):
        load_settings()


def test_the_example_values_are_in_single_quotes() -> None:
    example = (ROOT / ".env.example").read_text()

    secrets = re.findall(r"^[A-Z_]+=.*change-me.*$", example, re.MULTILINE)

    assert len(secrets) == 4
    assert all(re.fullmatch(r"[A-Z_]+='[^']+'", line) for line in secrets)
    assert "single quotes" in example
