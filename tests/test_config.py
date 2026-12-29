import re
from ipaddress import ip_network

import pytest

from applywell import new_push_keys
from applywell.clients.chat_model import longest_wait_seconds
from applywell.config import ConfigurationError, Settings, load_settings
from applywell.schemas.push import base64url_text
from applywell.schemas.resumes import ResumeLimits
from tests.conftest import ROOT

VALID = {
    "POSTGRES_USER": "applywell",
    "POSTGRES_PASSWORD": "a-real-database-password",
    "POSTGRES_DB": "applywell",
    "REDIS_PASSWORD": "a-real-redis-password",
    "SECRET_KEY": "a-real-secret-key-of-sufficient-length",
}
REQUIRED = tuple(VALID)
SECRETS = ("POSTGRES_PASSWORD", "REDIS_PASSWORD", "SECRET_KEY")
PUBLIC_HOST = "applywell.example.com"
MAIL = {"SMTP_HOST": "smtp.example.com", "SMTP_FROM": "Applywell <jobs@example.com>"}
ENCRYPTION_KEY = "a-real-encryption-key-of-sufficient-length"
PRODUCTION = MAIL | {
    "ALLOWED_HOSTS": PUBLIC_HOST,
    "PUBLIC_URL": f"https://{PUBLIC_HOST}",
    "ENCRYPTION_KEYS": ENCRYPTION_KEY,
}
COMPOSE_ONLY = {"COMPOSE_FILE", "COMPOSE_PROFILES", "WEB_PORT"}
NORMAL_ANSWER_SECONDS = 30
NUMERIC = tuple(
    name.upper()
    for name, field in Settings.model_fields.items()
    if field.annotation in (int, float)
)


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in (VALID | {"DEBUG": "true"}).items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEBUG", "false")
    set_all(monkeypatch, PRODUCTION)


def example_secrets() -> dict[str, str]:
    example = (ROOT / ".env.example").read_text()
    return dict(re.findall(r"^([A-Z_]+)='(local-only-[^']*)'$", example, re.MULTILINE))


def test_valid_environment_loads_with_documented_defaults() -> None:
    settings = load_settings()

    assert settings.allowed_hosts == ("localhost", "127.0.0.1")
    assert settings.secure_cookies is False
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
        ("SECRET_KEY", "too-short-to-be-a-key"),
        ("POSTGRES_PASSWORD", "change-me-app-password"),
        ("SECRET_KEY", "CHANGE-ME-secret-key-of-at-least-32-characters"),
        ("POSTGRES_PASSWORD", "  change-me-app-password"),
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


def test_the_example_values_start_a_local_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    example = (ROOT / ".env.example").read_text()
    for name, value in example_secrets().items():
        monkeypatch.setenv(name, value)

    assert set(example_secrets()) == set(SECRETS)
    assert re.search(r"^DEBUG=true$", example, re.MULTILINE)
    assert load_settings().debug is True


@pytest.mark.usefixtures("production")
def test_production_refuses_every_example_value_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in example_secrets().items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    for name, value in example_secrets().items():
        assert f"{name}: " in str(raised.value)
        assert value not in str(raised.value)


@pytest.mark.parametrize("value", [None, "", "false", "False", "0"])
def test_debug_off_or_unset_is_production(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("DEBUG")
    else:
        monkeypatch.setenv("DEBUG", value)
    set_all(monkeypatch, PRODUCTION)

    settings = load_settings()

    assert settings.debug is False
    assert settings.confirms_addresses is True
    assert settings.public_url == f"https://{PUBLIC_HOST}"
    assert settings.secure_cookies is True
    assert settings.allowed_hosts == (PUBLIC_HOST,)


@pytest.mark.parametrize("value", ["true", "True", "1"])
def test_debug_on_is_local_mode(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("DEBUG", value)

    settings = load_settings()

    assert settings.debug is True
    assert settings.confirms_addresses is False
    assert settings.public_url == "http://localhost:8080"
    assert settings.secure_cookies is False
    assert settings.allowed_hosts == ("localhost", "127.0.0.1")


def test_an_unreadable_debug_value_is_the_only_problem_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEBUG", "garbage")
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-only-database-password")

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert re.fullmatch(r"Invalid configuration:\n  DEBUG: [^\n]+", str(raised.value))


def test_trusted_proxies_are_addresses_and_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().trusted_proxies == ()
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8, 192.0.2.7,, fd00::/8")

    assert load_settings().trusted_proxies == (
        ip_network("10.0.0.0/8"),
        ip_network("192.0.2.7"),
        ip_network("fd00::/8"),
    )


@pytest.mark.parametrize("value", ["*", "proxy.example.com", "10.0.0.1/8"])
def test_a_proxy_that_is_no_address_stops_the_start(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", value)

    with pytest.raises(ConfigurationError, match="TRUSTED_PROXIES: list the IP addresses"):
        load_settings()


@pytest.mark.parametrize("secure", ["true", "false"])
def test_local_mode_takes_an_explicit_cookie_setting(
    monkeypatch: pytest.MonkeyPatch, secure: str
) -> None:
    monkeypatch.setenv("SESSION_COOKIE_SECURE", secure)

    assert load_settings().secure_cookies is (secure == "true")


@pytest.mark.usefixtures("production")
def test_another_invalid_setting_adds_no_problems_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POSTGRES_USER")
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-only-database-password")

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    reported = re.findall(r"^  ([A-Z_]+): ", str(raised.value), re.MULTILINE)
    assert reported == ["POSTGRES_USER", "POSTGRES_PASSWORD"]


@pytest.mark.parametrize("name", SECRETS)
@pytest.mark.parametrize("prefix", ["local-only-", "LOCAL-ONLY-", "change-me-"])
@pytest.mark.usefixtures("production")
def test_production_refuses_a_published_secret(
    monkeypatch: pytest.MonkeyPatch, name: str, prefix: str
) -> None:
    value = f"{prefix}value-long-enough-for-every-limit"
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=f"{name}: ") as raised:
        load_settings()

    assert value not in str(raised.value)


@pytest.mark.parametrize("name", SECRETS)
def test_local_mode_accepts_a_local_only_secret_in_capitals(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "LOCAL-ONLY-value-long-enough-for-every-limit")

    assert load_settings().debug is True


@pytest.mark.parametrize(
    ("name", "value"), [("ALLOWED_HOSTS", None), ("SESSION_COOKIE_SECURE", "false")]
)
@pytest.mark.usefixtures("production")
def test_production_needs_hosts_and_secure_cookies(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=f"{name}: "):
        load_settings()


@pytest.mark.usefixtures("production")
def test_every_production_problem_is_reported_together(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOWED_HOSTS")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("POSTGRES_PASSWORD", "local-only-database-password")
    monkeypatch.setenv("SECRET_KEY", "short")

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    for name in ("ALLOWED_HOSTS", "SESSION_COOKIE_SECURE", "POSTGRES_PASSWORD", "SECRET_KEY"):
        assert f"{name}: " in str(raised.value)


@pytest.mark.usefixtures("production")
def test_production_needs_a_key_to_encrypt_with(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ENCRYPTION_KEYS")

    with pytest.raises(ConfigurationError, match="ENCRYPTION_KEYS: "):
        load_settings()


def test_encryption_keys_are_listed_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().encryption_keys == ()
    newer = ENCRYPTION_KEY.replace("a-real", "a-newer")
    monkeypatch.setenv("ENCRYPTION_KEYS", f"{newer}, {ENCRYPTION_KEY}")

    settings = load_settings()

    assert [key.get_secret_value() for key in settings.encryption_keys] == [newer, ENCRYPTION_KEY]
    assert newer not in repr(settings)


@pytest.mark.parametrize(
    "keys",
    [
        "short",
        f"{ENCRYPTION_KEY},",
        f"{ENCRYPTION_KEY},short",
        "change-me-encryption-key-of-sufficient-length",
        "Local-Only-encryption-key-of-sufficient-length",
    ],
)
def test_unusable_encryption_keys_are_refused_without_being_echoed(
    monkeypatch: pytest.MonkeyPatch, keys: str
) -> None:
    monkeypatch.setenv("ENCRYPTION_KEYS", keys)

    with pytest.raises(ConfigurationError, match="ENCRYPTION_KEYS: ") as raised:
        load_settings()

    assert keys not in str(raised.value)


@pytest.mark.parametrize("hosts", ["localhost", "LocalHost,127.0.0.1,[::1]"])
def test_local_mode_allows_loopback_names(monkeypatch: pytest.MonkeyPatch, hosts: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", hosts)

    assert load_settings().allowed_hosts == tuple(hosts.split(","))


@pytest.mark.parametrize(
    "hosts", [PUBLIC_HOST, f"localhost,{PUBLIC_HOST}", "app.localhost", "192.168.1.10"]
)
def test_local_mode_refuses_any_other_name(monkeypatch: pytest.MonkeyPatch, hosts: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", hosts)

    with pytest.raises(ConfigurationError, match=r"ALLOWED_HOSTS: .*set DEBUG=false"):
        load_settings()


@pytest.mark.parametrize(
    ("debug", "value", "opened"),
    [
        ("true", None, True),
        ("true", "", True),
        ("true", "open", True),
        ("true", "first_account", False),
        ("false", None, False),
        ("false", "", False),
        ("false", "open", True),
        ("false", "first_account", False),
    ],
)
def test_who_may_sign_up_follows_the_mode_unless_set(
    monkeypatch: pytest.MonkeyPatch, debug: str, value: str | None, opened: bool
) -> None:
    monkeypatch.setenv("DEBUG", debug)
    set_all(monkeypatch, PRODUCTION | {"ALLOWED_HOSTS": "localhost"})
    monkeypatch.setenv("PUBLIC_URL", "https://localhost")
    if value is not None:
        monkeypatch.setenv("SIGN_UP", value)

    assert load_settings().open_sign_up is opened


@pytest.mark.usefixtures("production")
def test_production_needs_a_mail_server(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in MAIL:
        monkeypatch.delenv(name)

    with pytest.raises(ConfigurationError, match=r"confirmed by email .* SMTP_HOST and SMTP_FROM"):
        load_settings()


@pytest.mark.parametrize(
    "url",
    [
        None,
        f"http://{PUBLIC_HOST}",
        PUBLIC_HOST,
        f"https://{PUBLIC_HOST}/jobs",
        f"https://{PUBLIC_HOST}?a=b",
        f"https://person@{PUBLIC_HOST}",
        "https://",
        "javascript://alert",
    ],
)
@pytest.mark.usefixtures("production")
def test_production_needs_a_public_https_address(
    monkeypatch: pytest.MonkeyPatch, url: str | None
) -> None:
    monkeypatch.delenv("PUBLIC_URL")
    if url is not None:
        monkeypatch.setenv("PUBLIC_URL", url)

    with pytest.raises(ConfigurationError, match=r"PUBLIC_URL: .*production needs https"):
        load_settings()


@pytest.mark.parametrize("url", ["https://other.example.com", "https://[::1]:8443"])
@pytest.mark.usefixtures("production")
def test_the_public_address_is_one_the_dashboard_answers_to(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("PUBLIC_URL", url)

    with pytest.raises(ConfigurationError, match=r"PUBLIC_URL: .*one of ALLOWED_HOSTS"):
        load_settings()


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        (f"https://{PUBLIC_HOST}/", f"https://{PUBLIC_HOST}"),
        (f"https://{PUBLIC_HOST.upper()}:8443", f"https://{PUBLIC_HOST.upper()}:8443"),
    ],
)
@pytest.mark.usefixtures("production")
def test_the_public_address_may_have_a_port_and_a_final_slash(
    monkeypatch: pytest.MonkeyPatch, url: str, kept: str
) -> None:
    monkeypatch.setenv("PUBLIC_URL", url)

    assert load_settings().public_url == kept


@pytest.mark.parametrize(
    ("variables", "problem"),
    [
        (
            {"SMTP_TIMEOUT_SECONDS": "25"},
            "SMTP_TIMEOUT_SECONDS must be below TASK_DEADLINE_SECONDS",
        ),
        (
            {"ACCOUNT_EMAIL_LEASE_SECONDS": "45"},
            "ACCOUNT_EMAIL_LEASE_SECONDS must exceed TASK_TIME_LIMIT_SECONDS",
        ),
    ],
)
def test_an_account_email_has_time_to_be_sent(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], problem: str
) -> None:
    set_all(monkeypatch, MAIL | variables)

    with pytest.raises(ConfigurationError, match=problem):
        load_settings()


@pytest.mark.parametrize("value", ["everyone", "OPEN", "true"])
def test_an_unknown_sign_up_value_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("SIGN_UP", value)

    with pytest.raises(ConfigurationError, match=r"SIGN_UP: .*'first_account' or 'open'"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "most"), [("FEED_MAX_RESPONSE_BYTES", 50_000_000), ("FEED_MAX_POSTINGS", 40_000)]
)
def test_a_job_feed_is_never_larger_than_the_worker_has_memory_for(
    monkeypatch: pytest.MonkeyPatch, name: str, most: int
) -> None:
    monkeypatch.setenv(name, str(most))
    assert getattr(load_settings(), name.lower()) == most

    monkeypatch.setenv(name, str(most + 1))
    with pytest.raises(ConfigurationError, match=f"{name}: .* less than or equal to {most}"):
        load_settings()


@pytest.mark.parametrize("value", ["obscura", "Chromium", "none"])
def test_an_unknown_browser_is_refused_by_name(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("BROWSER_PROVIDER", value)

    with pytest.raises(ConfigurationError, match=r"BROWSER_PROVIDER: .*'chromium' or 'lightpanda'"):
        load_settings()


@pytest.mark.parametrize(
    ("provider", "in_use"),
    [("chromium", ("chromium",)), ("lightpanda", ("lightpanda", "chromium"))],
)
def test_chromium_is_always_there_for_the_person(
    monkeypatch: pytest.MonkeyPatch, provider: str, in_use: tuple[str, ...]
) -> None:
    monkeypatch.setenv("BROWSER_PROVIDER", provider)

    assert load_settings().browsers_in_use == in_use


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("BROWSER_TASK_DEADLINE_SECONDS", "750"),
        ("BROWSER_TASK_SOFT_TIME_LIMIT_SECONDS", "780"),
        ("BROWSER_TASK_TIME_LIMIT_SECONDS", "3600"),
    ],
)
def test_browser_task_limits_must_increase(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=r"BROWSER_TASK_.* must increase in that order"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [("BROWSER_SESSION_SECONDS", "630"), ("BROWSER_CONNECT_TIMEOUT_SECONDS", "40")],
)
def test_a_browser_session_must_end_by_its_own_limit_first(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match="BROWSER_TASK_DEADLINE_SECONDS must exceed"):
        load_settings()


def test_example_file_lists_every_setting() -> None:
    example = (ROOT / ".env.example").read_text()
    listed = set(re.findall(r"^(?:# )?([A-Z_]+)=", example, re.MULTILINE))

    assert listed == {name.upper() for name in Settings.model_fields} | COMPOSE_ONLY


def test_a_contact_lookup_needs_a_provider_and_its_key(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_settings().contact_lookup_provider is None
    monkeypatch.setenv("CONTACT_LOOKUP_PROVIDER", "hunter")
    with pytest.raises(ConfigurationError, match="go together"):
        load_settings()

    monkeypatch.setenv("CONTACT_LOOKUP_API_KEY", "a-key")
    settings = load_settings()

    assert settings.contact_lookup_provider == "hunter"
    assert "a-key" not in repr(settings)


def test_an_email_with_its_resume_has_to_fit_into_its_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENCRYPTION_KEYS", ENCRYPTION_KEY)
    monkeypatch.setenv("RECRUITER_EMAIL_TIMEOUT_SECONDS", "330")

    with pytest.raises(ConfigurationError, match="must exceed RECRUITER_EMAIL_TIMEOUT_SECONDS"):
        load_settings()

    monkeypatch.setenv("RECRUITER_EMAIL_TIMEOUT_SECONDS", "329")
    assert load_settings().recruiter_email_timeout_seconds == 329


@pytest.mark.parametrize("key", ["change-me", "a key\nof two lines", " a-key"])
def test_an_unusable_lookup_key_is_refused_without_being_echoed(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("CONTACT_LOOKUP_PROVIDER", "hunter")
    monkeypatch.setenv("CONTACT_LOOKUP_API_KEY", key)

    with pytest.raises(ConfigurationError, match="CONTACT_LOOKUP_API_KEY: ") as raised:
        load_settings()

    assert key not in str(raised.value)


@pytest.mark.usefixtures("production")
def test_allowed_hosts_are_comma_separated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", "localhost, host.docker.internal")
    monkeypatch.setenv("PUBLIC_URL", "https://host.docker.internal")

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
@pytest.mark.usefixtures("production")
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
@pytest.mark.usefixtures("production")
def test_a_host_name_or_address_is_accepted(monkeypatch: pytest.MonkeyPatch, host: str) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", host)
    monkeypatch.setenv("PUBLIC_URL", f"https://{host}")

    assert load_settings().allowed_hosts == (host,)


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("DEBUG", "garbage", "use true or false"),
        ("SESSION_COOKIE_SECURE", "garbage", "use true or false"),
        ("POSTGRES_PASSWORD", "short", "use at least 12 characters"),
        ("SECRET_KEY", "short", "use at least 32 characters"),
        (
            "POSTGRES_PASSWORD",
            "change-me-app-password",
            "replace the placeholder with your own value",
        ),
    ],
)
def test_a_problem_is_worded_for_the_person_fixing_it(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, problem: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert str(raised.value) == f"Invalid configuration:\n  {name}: {problem}"


@pytest.mark.usefixtures("production")
def test_missing_hosts_also_points_to_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOWED_HOSTS")

    with pytest.raises(ConfigurationError, match=r"ALLOWED_HOSTS: .*or set DEBUG=true"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ALLOWED_HOSTS", "*"),
        ("ALLOWED_HOSTS", " , "),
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
        ("SLOW_TASK_DEADLINE_SECONDS", "375"),
        ("SLOW_TASK_SOFT_TIME_LIMIT_SECONDS", "390"),
        ("SLOW_TASK_TIME_LIMIT_SECONDS", "3600"),
        ("BOARD_REFRESH_LEASE_SECONDS", "390"),
        ("RESUME_READING_LEASE_SECONDS", "390"),
        ("SKILL_MATCH_LEASE_SECONDS", "45"),
        ("APPLICATION_FORM_LEASE_SECONDS", "45"),
        ("APPLICATION_FORM_TIMEOUT_SECONDS", "25"),
        ("RESUME_READING_RETRY_SECONDS", "3601"),
        ("POSTING_READING_LEASE_SECONDS", "390"),
        ("POSTING_READING_RETRY_SECONDS", "901"),
        ("APPLICATION_LEASE_SECONDS", "390"),
        ("SUBMISSION_LEASE_SECONDS", "780"),
        ("APPLICATION_PAGE_LOAD_SECONDS", "120"),
        ("LIVE_VIEW_ABSENCE_SECONDS", "5"),
        ("ALERT_LEASE_SECONDS", "45"),
        ("PUSH_TIMEOUT_SECONDS", "25"),
        ("APPLICATION_RETRY_SECONDS", "901"),
        ("BOARD_RETRY_INTERVAL_SECONDS", "14401"),
        ("FEED_TIMEOUT_SECONDS", "360"),
        ("WORKDAY_DETAILS_SECONDS", "340"),
    ],
)
def test_inconsistent_setting_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=name):
        load_settings()


@pytest.mark.parametrize(("seconds", "fits"), [("114.9", True), ("115", False)])
def test_three_model_calls_and_a_parse_must_fit_in_a_slow_task(
    monkeypatch: pytest.MonkeyPatch, seconds: str, fits: bool
) -> None:
    monkeypatch.setenv("LLM_MODEL", "ollama:made-up")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", seconds)

    if fits:
        assert load_settings().slow_task_deadline_seconds == 360
        return
    with pytest.raises(ConfigurationError) as refused:
        load_settings()
    problem = "SLOW_TASK_DEADLINE_SECONDS must exceed three times LLM_TIMEOUT_SECONDS"
    assert problem in str(refused.value)


VISION = {
    "LLM_MODEL": "ollama:made-up",
    "LLM_VISION_MODEL": "groq:sees-pictures",
    "LLM_VISION_API_KEY": "sk-usable",
}


@pytest.mark.parametrize(("pages", "fits"), [("3", True), ("4", False)])
def test_copying_a_scan_must_fit_in_a_slow_task(
    monkeypatch: pytest.MonkeyPatch, pages: str, fits: bool
) -> None:
    set_all(monkeypatch, VISION | {"RESUME_PICTURE_MAX_PAGES": pages})

    if fits:
        assert load_settings().vision_model() is not None
        return
    with pytest.raises(ConfigurationError, match="RESUME_PICTURE_MAX_PAGES"):
        load_settings()


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"LLM_MODEL": ""}, "LLM_MODEL must be set when LLM_VISION_MODEL is"),
        ({"LLM_VISION_API_KEY": ""}, "LLM_VISION_API_KEY is required for groq"),
        ({"LLM_VISION_MODEL": "sees-pictures"}, "LLM_VISION_MODEL must be provider:model"),
        (
            {
                "LLM_VISION_MODEL": "anthropic:sees-pictures",
                "LLM_VISION_STRUCTURED_OUTPUT_METHOD": "json_mode",
            },
            "LLM_VISION_STRUCTURED_OUTPUT_METHOD=json_mode is not supported by anthropic",
        ),
    ],
)
def test_an_unusable_vision_model_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, str], problem: str
) -> None:
    set_all(monkeypatch, VISION | changes)

    with pytest.raises(ConfigurationError, match=problem) as refused:
        load_settings()

    assert "sk-usable" not in str(refused.value)


@pytest.mark.parametrize(
    ("model", "base_url", "recipient"),
    [
        ("google_genai:sees-pictures", None, "Google"),
        ("openai:sees-pictures", "https://ai.example.com:8443/v1", "ai.example.com"),
    ],
)
def test_the_recipient_of_pictures_is_the_provider_or_the_named_server(
    monkeypatch: pytest.MonkeyPatch, model: str, base_url: str | None, recipient: str
) -> None:
    address = {"LLM_VISION_BASE_URL": base_url} if base_url else {}
    set_all(monkeypatch, VISION | {"LLM_VISION_MODEL": model} | address)

    vision = load_settings().vision_model()

    assert vision is not None
    assert vision.recipient == recipient


def test_pictures_go_to_the_vision_model_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    fallback = {"LLM_FALLBACK_MODEL": "ollama:spare", "LLM_STRUCTURED_OUTPUT_METHOD": "json_mode"}
    set_all(monkeypatch, VISION | fallback)

    settings = load_settings().for_pictures()

    assert [choice.name for choice in settings.chat_models()] == ["sees-pictures"]
    assert settings.llm_structured_output_method is None


def test_by_default_a_hanging_model_and_its_fallback_fit_in_a_slow_task() -> None:
    settings = load_settings()

    hanging = longest_wait_seconds(settings.llm_max_retries, settings.llm_timeout_seconds)
    used = ResumeLimits().timeout_seconds + hanging + NORMAL_ANSWER_SECONDS

    assert used < settings.slow_task_deadline_seconds


def test_without_a_model_the_model_timeout_limits_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SLOW_TASK_DEADLINE_SECONDS", "25")
    monkeypatch.setenv("FEED_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("WORKDAY_DETAILS_SECONDS", "0")

    assert load_settings().llm_model is None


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

    secrets = re.findall(r"^[A-Z_]+=.*local-only-.*$", example, re.MULTILINE)

    assert len(secrets) == 3
    assert all(re.fullmatch(r"[A-Z_]+='[^']+'", line) for line in secrets)
    assert "single quotes" in example


SIGN_IN = {"SMTP_USERNAME": "jobs@example.com", "SMTP_PASSWORD": "mail pässword $#"}


def set_all(monkeypatch: pytest.MonkeyPatch, variables: dict[str, str]) -> None:
    for name, value in variables.items():
        monkeypatch.setenv(name, value)


def test_email_is_optional() -> None:
    settings = load_settings()

    assert settings.smtp_host is None
    assert settings.smtp_from is None


@pytest.mark.usefixtures("production")
def test_a_complete_mail_setup_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    set_all(monkeypatch, MAIL | SIGN_IN)

    settings = load_settings()

    assert settings.smtp_security == "starttls"
    assert settings.smtp_from is not None
    assert settings.smtp_from.display_name == "Applywell"
    assert settings.smtp_from.address == "jobs@example.com"
    assert settings.smtp_password is not None
    assert settings.smtp_password.get_secret_value() == SIGN_IN["SMTP_PASSWORD"]
    assert SIGN_IN["SMTP_PASSWORD"] not in repr(settings)


@pytest.mark.parametrize(
    ("variables", "missing"),
    [
        ({"SMTP_HOST": "smtp.example.com"}, "SMTP_FROM"),
        ({"SMTP_FROM": "jobs@example.com"}, "SMTP_HOST"),
        ({"SMTP_PORT": "2525"}, "SMTP_HOST, SMTP_FROM"),
        ({"SMTP_SECURITY": "tls"}, "SMTP_HOST, SMTP_FROM"),
        ({"SMTP_TIMEOUT_SECONDS": "5"}, "SMTP_HOST, SMTP_FROM"),
        (MAIL | {"SMTP_USERNAME": "jobs@example.com"}, "SMTP_PASSWORD"),
        (MAIL | {"SMTP_PASSWORD": "a-mail-password"}, "SMTP_USERNAME"),
    ],
)
def test_a_partly_set_up_mail_server_is_refused(
    monkeypatch: pytest.MonkeyPatch, variables: dict[str, str], missing: str
) -> None:
    set_all(monkeypatch, variables)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert str(raised.value) == (
        "Invalid configuration:\n  SETTINGS: email is partly set up: "
        f"also set {missing}, or remove every SMTP_ variable"
    )


def test_empty_mail_variables_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    set_all(monkeypatch, {"SMTP_HOST": "", "SMTP_FROM": "", "SMTP_PASSWORD": ""})

    assert load_settings().smtp_host is None


def test_local_mode_allows_unencrypted_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    set_all(monkeypatch, MAIL | {"SMTP_SECURITY": "none"})

    assert load_settings().smtp_security == "none"


@pytest.mark.usefixtures("production")
def test_production_refuses_unencrypted_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    set_all(monkeypatch, MAIL | {"SMTP_SECURITY": "none"})

    with pytest.raises(ConfigurationError, match=r"SMTP_SECURITY: use starttls or tls"):
        load_settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SMTP_HOST", "smtp://smtp.example.com"),
        ("SMTP_HOST", "smtp.example.com:587"),
        ("SMTP_HOST", "[::1]"),
        ("SMTP_HOST", "a" * 64 + ".example.com"),
        ("SMTP_PORT", "0"),
        ("SMTP_PORT", "65536"),
        ("SMTP_SECURITY", "ssl"),
        ("SMTP_TIMEOUT_SECONDS", "0"),
        ("SMTP_TIMEOUT_SECONDS", "inf"),
        ("SMTP_FROM", "Applywell"),
        ("SMTP_USERNAME", "jobs\udcff"),
        ("SMTP_PASSWORD", "latin-1-password\udcff"),
        ("SMTP_FROM", "Applywell\r\nBcc: x@example.com <jobs@example.com>"),
    ],
)
def test_an_unusable_mail_value_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    set_all(monkeypatch, MAIL | {name: value})

    with pytest.raises(ConfigurationError, match=f"{name}: "):
        load_settings()


@pytest.mark.parametrize("sender", ["jobs@home.local", "jobs@localhost"])
def test_a_home_network_sender_is_told_why(monkeypatch: pytest.MonkeyPatch, sender: str) -> None:
    set_all(monkeypatch, MAIL | {"SMTP_FROM": sender})

    with pytest.raises(ConfigurationError, match=r"SMTP_FROM: .*public domain, not localhost"):
        load_settings()


@pytest.mark.parametrize("host", ["mail", "192.0.2.10", "::1", "smtp.example.com"])
def test_a_mail_server_name_or_address_is_accepted(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    set_all(monkeypatch, MAIL | {"SMTP_HOST": host})

    assert load_settings().smtp_host == host


@pytest.mark.parametrize("prefix", ["LLM", "LLM_FALLBACK", "LLM_VISION"])
@pytest.mark.parametrize("key", ["sk-first\nsecond", "sk-tab\there", "sk-\N{SNOWMAN}", "sk-\x7f"])
def test_a_model_key_that_cannot_be_sent_is_refused(
    monkeypatch: pytest.MonkeyPatch, required_environment: None, prefix: str, key: str
) -> None:
    monkeypatch.setenv("LLM_MODEL", "groq:small-model")
    monkeypatch.setenv("LLM_API_KEY", "sk-usable")
    monkeypatch.setenv(f"{prefix}_MODEL", "groq:small-model")
    monkeypatch.setenv(f"{prefix}_API_KEY", key)

    with pytest.raises(ConfigurationError, match=f"{prefix}_API_KEY: copy the key again") as raised:
        load_settings()

    assert "sk-" not in str(raised.value)


@pytest.mark.parametrize("name", ["LOGIN_ACCOUNT_MAX_ATTEMPTS", "LOGIN_ADDRESS_MAX_ATTEMPTS"])
def test_a_looser_sign_in_limit_cannot_be_below_the_strict_one(
    required_environment: None, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("LOGIN_MAX_ATTEMPTS", "8")
    monkeypatch.setenv(name, "7")

    with pytest.raises(ConfigurationError, match="must not be below LOGIN_MAX_ATTEMPTS"):
        load_settings()

    monkeypatch.setenv(name, "8")
    assert load_settings().login_max_attempts == 8


PUSH_KEY = base64url_text(b"\x01" * 32)


def test_local_mode_needs_nothing_for_alerts() -> None:
    settings = load_settings()

    assert settings.vapid_private_key is None


@pytest.mark.usefixtures("production")
def test_production_starts_without_alert_keys() -> None:
    assert load_settings().vapid_private_key is None


def test_a_complete_alert_setup_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAPID_PRIVATE_KEY", PUSH_KEY)
    monkeypatch.setenv("VAPID_CONTACT_EMAIL", "owner@example.com")

    settings = load_settings()

    assert settings.vapid_contact_email == "owner@example.com"
    assert PUSH_KEY not in repr(settings)


@pytest.mark.parametrize(
    ("name", "value", "missing"),
    [
        ("VAPID_PRIVATE_KEY", PUSH_KEY, "VAPID_CONTACT_EMAIL"),
        ("VAPID_CONTACT_EMAIL", "owner@example.com", "VAPID_PRIVATE_KEY"),
    ],
)
def test_half_an_alert_setup_is_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, missing: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=f"partly set up: also set {missing}"):
        load_settings()


@pytest.mark.parametrize("value", ["change-me", "A" * 43, PUSH_KEY + "x", f" {PUSH_KEY}"])
def test_an_unusable_alert_key_is_refused_without_being_echoed(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("VAPID_PRIVATE_KEY", value)
    monkeypatch.setenv("VAPID_CONTACT_EMAIL", "owner@example.com")

    with pytest.raises(
        ConfigurationError, match="VAPID_PRIVATE_KEY: is not a usable key"
    ) as raised:
        load_settings()

    assert value.strip() not in str(raised.value)


def test_the_printed_key_is_one_the_app_takes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    new_push_keys.main()

    name, value = capsys.readouterr().out.strip().split("=", 1)
    monkeypatch.setenv(name, value.strip("'"))
    monkeypatch.setenv("VAPID_CONTACT_EMAIL", "owner@example.com")
    assert load_settings().vapid_private_key is not None
