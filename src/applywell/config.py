import re
from ipaddress import (
    AddressValueError,
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import ErrorDetails
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from applywell.schemas.autopilot import CompanyLimit
from applywell.schemas.llm import (
    PROVIDERS_WITHOUT_JSON_MODE,
    ModelChoice,
    ReasoningEffort,
    StructuredOutputMethod,
)
from applywell.schemas.mail import EmailAddress, Mailbox, SmtpSecurity, parse_mailbox
from applywell.schemas.push import vapid_keys
from applywell.schemas.resumes import LARGEST_TEXT_READ_BYTES, ResumeLimits

PLACEHOLDER_PREFIX = "change-me"
LOCAL_ONLY_PREFIX = "local-only-"
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})
LOCAL_DEFAULT_HOSTS = ("localhost", "127.0.0.1")
MIN_PASSWORD_LENGTH = 12
MIN_SECRET_KEY_LENGTH = 32
MAX_HOST_LABEL_LENGTH = 63
REDIS_PASSWORD_PATTERN = re.compile(r"[A-Za-z0-9._~-]+")
HOST_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*")
PUBLIC_AUTHORITY_PATTERN = re.compile(r"([A-Za-z0-9._-]+|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?")
NUMERIC_LABEL_PATTERN = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")

type SignUpPolicy = Literal["first_account", "open"]
type BrowserKind = Literal["chromium", "lightpanda"]


class ConfigurationError(Exception):
    pass


def can_match_a_host_header(host: str) -> bool:
    # Browsers send one canonical spelling of an IP address, and only that one can match.
    try:
        if host.startswith("[") and host.endswith("]"):
            address = IPv6Address(host[1:-1])
            return (
                address.compressed == host[1:-1].lower()
                and address.scope_id is None
                and address.ipv4_mapped is None
            )
        if not HOST_NAME_PATTERN.fullmatch(host):
            return False
        if NUMERIC_LABEL_PATTERN.fullmatch(host.rsplit(".", 1)[-1]):
            IPv4Address(host)
    except AddressValueError:
        return False
    return True


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True, hide_input_in_errors=True, frozen=True)

    # Declared first: field validators only see the fields declared before theirs.
    debug: bool = False

    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=MIN_PASSWORD_LENGTH)
    postgres_db: str = Field(min_length=1)
    postgres_host: str = "db"
    postgres_port: int = Field(default=5432, ge=1, le=65535)

    redis_password: SecretStr = Field(min_length=MIN_PASSWORD_LENGTH)
    redis_host: str = "redis"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_database: int = Field(default=0, ge=0, le=1023)
    redis_timeout_seconds: float = Field(default=3, ge=0.1, le=60)
    redis_pool_size: int = Field(default=10, ge=1, le=100)

    secret_key: SecretStr = Field(min_length=MIN_SECRET_KEY_LENGTH)
    encryption_keys: Annotated[tuple[SecretStr, ...], NoDecode] = Field(
        default=(), validate_default=True
    )

    contact_lookup_provider: Literal["hunter"] | None = None
    contact_lookup_api_key: SecretStr | None = None
    contact_lookup_timeout_seconds: float = Field(default=15, ge=0.1, le=60)
    contact_lookup_days: int = Field(default=30, ge=1, le=365)
    recruiter_emails_per_day: int = Field(default=20, ge=1, le=200)
    recruiter_email_gap_seconds: int = Field(default=120, ge=0, le=86_400)
    recruiter_email_timeout_seconds: float = Field(default=120, ge=0.1, le=1800)
    recruiter_email_max_attempts: int = Field(default=6, ge=1, le=20)
    recruiter_email_retry_seconds: int = Field(default=300, ge=1, le=86_400)

    allowed_hosts: Annotated[tuple[str, ...], NoDecode] = Field(default=(), validate_default=True)
    trusted_proxies: Annotated[tuple[IPv4Network | IPv6Network, ...], NoDecode] = ()
    session_cookie_secure: bool | None = None
    session_lifetime_seconds: int = Field(default=43_200, ge=1, le=2_592_000)
    login_max_attempts: int = Field(default=5, ge=1, le=100)
    login_window_seconds: int = Field(default=300, ge=1, le=86_400)
    login_account_max_attempts: int = Field(default=50, ge=1, le=1000)
    login_account_window_seconds: int = Field(default=900, ge=1, le=86_400)
    login_address_max_attempts: int = Field(default=30, ge=1, le=1000)
    login_address_window_seconds: int = Field(default=300, ge=1, le=86_400)
    sign_up_max_attempts: int = Field(default=10, ge=1, le=1000)
    sign_up_window_seconds: int = Field(default=3600, ge=1, le=86_400)
    password_change_max_attempts: int = Field(default=5, ge=1, le=100)
    password_change_window_seconds: int = Field(default=900, ge=1, le=86_400)
    sign_up: SignUpPolicy | None = None

    smtp_host: str | None = None
    smtp_port: int | None = Field(default=None, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: Annotated[Mailbox | None, NoDecode] = None
    smtp_security: SmtpSecurity = "starttls"
    smtp_timeout_seconds: float = Field(default=15, ge=0.1, le=120)

    public_url: str = Field(default="http://localhost:8080", validate_default=True)
    confirm_link_lifetime_seconds: int = Field(default=86_400, ge=60, le=2_592_000)
    reset_link_lifetime_seconds: int = Field(default=3600, ge=60, le=86_400)
    account_email_max_requests: int = Field(default=5, ge=1, le=100)
    account_email_address_max_requests: int = Field(default=20, ge=1, le=1000)
    account_email_window_seconds: int = Field(default=3600, ge=1, le=86_400)
    account_email_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    account_email_sweep_limit: int = Field(default=50, ge=1, le=1000)
    account_email_lease_seconds: int = Field(default=60, ge=2, le=86_400)
    account_email_max_attempts: int = Field(default=5, ge=1, le=20)
    account_email_retry_seconds: int = Field(default=60, ge=1, le=86_400)

    vapid_private_key: SecretStr | None = None
    vapid_contact_email: EmailAddress | None = None
    push_timeout_seconds: float = Field(default=10, ge=0.1, le=60)
    push_test_max_attempts: int = Field(default=5, ge=1, le=100)
    push_test_window_seconds: int = Field(default=300, ge=1, le=86_400)
    alert_gather_seconds: int = Field(default=120, ge=0, le=86_400)
    alert_spacing_seconds: int = Field(default=3600, ge=0, le=604_800)
    alert_lifetime_seconds: int = Field(default=86_400, ge=60, le=2_419_200)
    alert_sweep_interval_seconds: float = Field(default=15, ge=1, le=3600)
    alert_sweep_limit: int = Field(default=50, ge=1, le=1000)
    alert_lease_seconds: int = Field(default=60, ge=2, le=86_400)
    alert_max_attempts: int = Field(default=5, ge=1, le=20)
    alert_retry_seconds: int = Field(default=60, ge=1, le=86_400)

    db_pool_size: int = Field(default=5, ge=1, le=100)
    db_max_overflow: int = Field(default=5, ge=0, le=100)
    db_pool_timeout_seconds: float = Field(default=10, ge=0.1, le=300)
    db_connect_timeout_seconds: int = Field(default=5, ge=2, le=60)
    db_statement_timeout_seconds: float = Field(default=15, ge=0.1, le=3600)

    heartbeat_interval_seconds: float = Field(default=5, ge=0.1, le=300)
    heartbeat_timeout_seconds: float = Field(default=15, ge=0.1, le=900)
    events_retention_count: int = Field(default=1000, ge=1, le=1_000_000)
    events_prune_interval_seconds: float = Field(default=300, ge=1, le=86_400)
    sessions_prune_interval_seconds: float = Field(default=3600, ge=1, le=86_400)
    live_queue_size: int = Field(default=100, ge=1, le=10_000)
    listener_backoff_initial_seconds: float = Field(default=0.5, ge=0.1, le=60)
    listener_backoff_max_seconds: float = Field(default=10, ge=0.1, le=300)
    listener_keepalive_idle_seconds: int = Field(default=30, ge=1, le=7200)
    listener_keepalive_interval_seconds: int = Field(default=10, ge=1, le=600)
    listener_keepalive_count: int = Field(default=3, ge=1, le=20)
    worker_concurrency: int = Field(default=2, ge=1, le=64)
    worker_db_pool_size: int = Field(default=1, ge=1, le=100)
    worker_db_max_overflow: int = Field(default=1, ge=0, le=100)
    worker_soft_shutdown_seconds: float = Field(default=10, ge=0, lt=20)
    task_deadline_seconds: float = Field(default=25, ge=0.1, le=3600)
    task_soft_time_limit_seconds: int = Field(default=30, ge=1, le=3600)
    task_time_limit_seconds: int = Field(default=45, ge=2, le=7200)
    broker_visibility_timeout_seconds: int = Field(default=3600, ge=1, le=86_400)
    broker_publish_max_retries: int = Field(default=1, ge=0, le=10)
    broker_publish_retry_interval_seconds: float = Field(default=0.2, ge=0, le=10)
    prune_max_retries: int = Field(default=3, ge=0, le=20)
    shutdown_timeout_seconds: int = Field(default=10, ge=1, lt=20)
    db_migration_lock_timeout_seconds: float = Field(default=10, ge=0.1, le=600)
    feed_timeout_seconds: float = Field(default=20, ge=0.1, le=300)
    feed_max_response_bytes: int = Field(default=25_000_000, ge=1, le=200_000_000)
    feed_max_postings: int = Field(default=20_000, ge=1, le=100_000)
    workday_jobs_per_company: int = Field(default=600, ge=20, le=2_000)
    workday_details_seconds: float = Field(default=60, ge=0, le=3600)
    workday_pause_seconds: float = Field(default=0.5, ge=0, le=60)
    board_sweep_interval_seconds: float = Field(default=60, ge=1, le=3600)
    board_sweep_limit: int = Field(default=20, ge=1, le=1000)
    board_refresh_interval_seconds: int = Field(default=14_400, ge=1, le=604_800)
    application_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    application_sweep_limit: int = Field(default=10, ge=1, le=1000)
    application_lease_seconds: int = Field(default=420, ge=2, le=86_400)
    application_max_attempts: int = Field(default=3, ge=1, le=20)
    application_retry_seconds: int = Field(default=60, ge=1, le=86_400)
    application_wait_seconds: int = Field(default=900, ge=1, le=86_400)
    application_form_timeout_seconds: float = Field(default=15, ge=0.1, le=300)
    application_form_max_response_bytes: int = Field(default=5_000_000, ge=1, le=25_000_000)
    application_form_lease_seconds: int = Field(default=60, ge=2, le=86_400)
    application_form_retry_seconds: int = Field(default=900, ge=1, le=604_800)
    application_form_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    application_form_sweep_limit: int = Field(default=20, ge=1, le=1000)
    applications_per_day: int = Field(default=10, ge=1, le=100)
    autopilot_after_applications: int = Field(default=10, ge=0, le=1000)
    autopilot_sweep_interval_seconds: float = Field(default=300, ge=1, le=86_400)
    autopilot_sweep_limit: int = Field(default=20, ge=1, le=1000)
    applications_per_company: int = Field(default=2, ge=1, le=100)
    company_limit_days: int = Field(default=30, ge=1, le=365)
    submission_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    submission_sweep_limit: int = Field(default=10, ge=1, le=1000)
    submission_lease_seconds: int = Field(default=840, ge=2, le=86_400)
    submission_max_attempts: int = Field(default=3, ge=1, le=20)
    submission_retry_seconds: int = Field(default=300, ge=1, le=86_400)
    application_page_step_seconds: float = Field(default=15, ge=0.1, le=300)
    application_page_load_seconds: float = Field(default=60, ge=0.1, le=600)
    live_view_arrival_seconds: float = Field(default=30, ge=0.1, le=300)
    live_view_absence_seconds: float = Field(default=180, ge=0.1, le=600)
    live_view_quiet_seconds: float = Field(default=5, ge=0.1, le=60)
    live_view_frames_per_second: float = Field(default=8, ge=0.1, le=30)
    live_view_picture_quality: int = Field(default=60, ge=1, le=100)
    live_viewers_at_once: int = Field(default=20, ge=1, le=1000)
    board_retry_interval_seconds: int = Field(default=900, ge=1, le=86_400)
    board_refresh_lease_seconds: int = Field(default=420, ge=2, le=86_400)
    starter_companies: bool = True
    slow_task_deadline_seconds: float = Field(default=360, ge=0.1, le=3600)
    slow_task_soft_time_limit_seconds: int = Field(default=375, ge=1, le=3600)
    slow_task_time_limit_seconds: int = Field(default=390, ge=2, le=7200)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    resume_upload_max_attempts: int = Field(default=20, ge=1, le=1000)
    resume_upload_window_seconds: int = Field(default=3600, ge=1, le=86_400)
    resume_uploads_at_once: int = Field(default=3, ge=1, le=20)
    resume_upload_receive_seconds: float = Field(default=180, ge=0.1, le=3600)
    resume_picture_max_pages: int = Field(default=3, ge=1, le=10)
    resume_facts_max_bytes: int = Field(default=10_000, ge=1_000, le=LARGEST_TEXT_READ_BYTES)
    posting_requirements_max_bytes: int = Field(default=12_000, ge=1_000, le=200_000)
    application_facts_max_bytes: int = Field(default=8_000, ge=1_000, le=200_000)
    application_questions_max_bytes: int = Field(default=6_000, ge=1_000, le=200_000)
    resume_reading_lease_seconds: int = Field(default=420, ge=2, le=86_400)
    resume_reading_max_attempts: int = Field(default=3, ge=1, le=20)
    resume_reading_retry_seconds: int = Field(default=60, ge=1, le=86_400)
    resume_reading_wait_seconds: int = Field(default=3600, ge=1, le=86_400)
    resume_sweep_interval_seconds: float = Field(default=15, ge=1, le=3600)
    resume_sweep_limit: int = Field(default=20, ge=1, le=1000)
    posting_reading_per_day: int = Field(default=50, ge=0, le=100_000)
    posting_reading_jobs_per_account: int = Field(default=100, ge=1, le=1000)
    posting_reading_accounts_at_once: int = Field(default=10, ge=1, le=1000)
    posting_reading_lease_seconds: int = Field(default=420, ge=2, le=86_400)
    posting_reading_max_attempts: int = Field(default=3, ge=1, le=20)
    posting_reading_retry_seconds: int = Field(default=60, ge=1, le=86_400)
    posting_reading_wait_seconds: int = Field(default=900, ge=1, le=86_400)
    posting_sweep_interval_seconds: float = Field(default=30, ge=1, le=3600)
    posting_sweep_limit: int = Field(default=5, ge=1, le=1000)
    posting_comparison_batch: int = Field(default=200, ge=1, le=10_000)
    posting_comparison_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    posting_comparison_sweep_limit: int = Field(default=20, ge=1, le=1000)
    skill_match_gather_seconds: int = Field(default=300, ge=1, le=3600)
    skill_match_lease_seconds: int = Field(default=60, ge=2, le=86_400)
    skill_match_max_attempts: int = Field(default=3, ge=1, le=20)
    skill_match_max_searches: int = Field(default=300, ge=1, le=300)
    skill_match_sweep_interval_seconds: float = Field(default=5, ge=1, le=3600)
    skill_match_sweep_limit: int = Field(default=20, ge=1, le=1000)

    browser_provider: BrowserKind = "chromium"
    browser_host: str = "browser"
    browser_port: int = Field(default=9223, ge=1, le=65535)
    lightpanda_host: str = "lightpanda"
    lightpanda_port: int = Field(default=9223, ge=1, le=65535)
    browser_connect_timeout_seconds: float = Field(default=30, ge=0.1, le=300)
    browser_connect_retry_seconds: float = Field(default=0.5, ge=0.1, le=60)
    browser_session_seconds: float = Field(default=600, ge=0.1, le=7200)
    browser_sessions_at_once: int = Field(default=2, ge=1, le=10)
    browser_task_deadline_seconds: float = Field(default=720, ge=0.1, le=10_800)
    browser_task_soft_time_limit_seconds: int = Field(default=750, ge=1, le=10_800)
    browser_task_time_limit_seconds: int = Field(default=780, ge=2, le=14_400)

    llm_model: str | None = None
    llm_api_key: SecretStr | None = None
    llm_base_url: str | None = None
    llm_fallback_model: str | None = None
    llm_fallback_api_key: SecretStr | None = None
    llm_fallback_base_url: str | None = None
    llm_vision_model: str | None = None
    llm_vision_api_key: SecretStr | None = None
    llm_vision_base_url: str | None = None
    llm_vision_structured_output_method: StructuredOutputMethod | None = None
    llm_structured_output_method: StructuredOutputMethod | None = None
    llm_timeout_seconds: float = Field(default=60, ge=1, le=600)
    llm_max_retries: int = Field(default=2, ge=0, le=10)
    llm_temperature: float | None = Field(default=None, ge=0, le=2)
    llm_max_output_tokens: int | None = Field(default=None, ge=256, le=131_072)
    llm_reasoning_effort: ReasoningEffort | None = None

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def split_hosts(cls, value: object) -> object:
        if isinstance(value, str):
            hosts = tuple(host.strip() for host in value.split(",") if host.strip())
            if not hosts:
                raise ValueError("list at least one host name")
            return hosts
        return value

    @field_validator("allowed_hosts")
    @classmethod
    def require_hosts_fit_for_mode(
        cls, hosts: tuple[str, ...], info: ValidationInfo
    ) -> tuple[str, ...]:
        if not hosts:
            if info.data.get("debug") is False:
                raise ValueError(
                    "set it to the host names people use to open the dashboard, separated by "
                    "commas, or set DEBUG=true on your own machine"
                )
            return LOCAL_DEFAULT_HOSTS
        if any("*" in host for host in hosts):
            raise ValueError("write each host name in full, without wildcards")
        if not all(can_match_a_host_header(host) for host in hosts):
            raise ValueError(
                "write only the name or IP address, without https://, a port, a path or a "
                "final dot; put IPv6 in brackets, in its short form, and write international "
                "names in their xn-- form"
            )
        if info.data.get("debug") is True and any(
            host.lower() not in LOOPBACK_HOSTS for host in hosts
        ):
            raise ValueError(
                "with DEBUG=true only localhost, 127.0.0.1 and [::1] are allowed; "
                "set DEBUG=false to serve any other name"
            )
        return hosts

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def split_networks(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return tuple(ip_network(part.strip()) for part in value.split(",") if part.strip())
        except ValueError:
            raise ValueError(
                "list the IP addresses or networks of your own proxies, separated by commas, "
                "such as 172.16.0.0/12"
            ) from None

    @field_validator("session_cookie_secure")
    @classmethod
    def require_secure_cookie_in_production(
        cls, secure: bool | None, info: ValidationInfo
    ) -> bool | None:
        if secure is False and info.data.get("debug") is False:
            raise ValueError("remove it or set it to true; only DEBUG=true allows false")
        return secure

    @field_validator("public_url")
    @classmethod
    def require_a_bare_public_address(cls, url: str, info: ValidationInfo) -> str:
        bare = url.removesuffix("/")
        scheme, _, authority = bare.partition("://")
        schemes = ("https",) if info.data.get("debug") is False else ("http", "https")
        if scheme not in schemes or not PUBLIC_AUTHORITY_PATTERN.fullmatch(authority):
            raise ValueError(
                "set it to the address people open the dashboard at, such as "
                "https://applywell.example.com, without a path; production needs https"
            )
        hosts = info.data.get("allowed_hosts", ())
        if (
            hosts
            and info.data.get("debug") is False
            and _host(authority).lower() not in {host.lower() for host in hosts}
        ):
            raise ValueError("its host name must be one of ALLOWED_HOSTS")
        return bare

    @field_validator("encryption_keys", mode="before")
    @classmethod
    def split_keys(cls, value: object) -> object:
        return tuple(key.strip() for key in value.split(",")) if isinstance(value, str) else value

    @field_validator("encryption_keys")
    @classmethod
    def require_usable_keys(
        cls, keys: tuple[SecretStr, ...], info: ValidationInfo
    ) -> tuple[SecretStr, ...]:
        if not keys and info.data.get("debug") is False:
            raise ValueError("production encrypts what people entrust to it; set your own key")
        values = [key.get_secret_value() for key in keys]
        if any(len(value) < MIN_SECRET_KEY_LENGTH for value in values):
            raise ValueError(
                f"write keys of at least {MIN_SECRET_KEY_LENGTH} characters with a comma between"
            )
        if any(
            value.lower().startswith((PLACEHOLDER_PREFIX, LOCAL_ONLY_PREFIX)) for value in values
        ):
            raise ValueError("replace the placeholder with your own value")
        return keys

    @field_validator("smtp_host")
    @classmethod
    def require_bare_host(cls, host: str | None) -> str | None:
        if host is None:
            return None
        try:
            ip_address(host)
        except ValueError:
            if not HOST_NAME_PATTERN.fullmatch(host) or any(
                len(label) > MAX_HOST_LABEL_LENGTH for label in host.split(".")
            ):
                raise ValueError(
                    "write only the server's name or IP address, without a scheme, port or brackets"
                ) from None
        return host

    @field_validator("smtp_username", "smtp_password")
    @classmethod
    def require_utf8(cls, value: str | SecretStr | None) -> str | SecretStr | None:
        text = value.get_secret_value() if isinstance(value, SecretStr) else value
        try:
            (text or "").encode()
        except UnicodeEncodeError:
            raise ValueError("save it as UTF-8 text") from None
        return value

    @field_validator("smtp_from", mode="before")
    @classmethod
    def parse_sender(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return parse_mailbox(value)
        except ValueError:
            raise ValueError(
                "write one address, such as jobs@example.com or Applywell <jobs@example.com>, "
                "with a public domain, not localhost or .local"
            ) from None

    @field_validator("smtp_security")
    @classmethod
    def require_encryption_in_production(
        cls, security: SmtpSecurity, info: ValidationInfo
    ) -> SmtpSecurity:
        if security == "none" and info.data.get("debug") is False:
            raise ValueError("use starttls or tls; only DEBUG=true allows none")
        return security

    @field_validator("vapid_private_key")
    @classmethod
    def require_usable_push_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            try:
                vapid_keys(value.get_secret_value())
            except ValueError:
                raise ValueError(
                    "is not a usable key; make one with python -m applywell.new_push_keys"
                ) from None
        return value

    @field_validator("redis_password")
    @classmethod
    def require_config_safe_characters(cls, value: SecretStr) -> SecretStr:
        if not REDIS_PASSWORD_PATTERN.fullmatch(value.get_secret_value()):
            raise ValueError("use only letters, digits and the characters . _ ~ -")
        return value

    @field_validator(
        "postgres_password",
        "redis_password",
        "secret_key",
        "llm_api_key",
        "llm_fallback_api_key",
        "llm_vision_api_key",
        "contact_lookup_api_key",
    )
    @classmethod
    def refuse_unusable_secret(
        cls, value: SecretStr | None, info: ValidationInfo
    ) -> SecretStr | None:
        if value is None:
            return None
        secret = value.get_secret_value()
        if secret != secret.strip():
            raise ValueError("remove the spaces at the start or end")
        # A model key is sent as a header; the client reports a bad one as a network failure.
        is_model_key = str(info.field_name).startswith(("llm_", "contact_lookup_"))
        if is_model_key and not (secret.isascii() and secret.isprintable()):
            raise ValueError("copy the key again: it has a line break or another odd character")
        if secret.lower().startswith(PLACEHOLDER_PREFIX):
            raise ValueError("replace the placeholder with your own value")
        if info.data.get("debug") is False and secret.lower().startswith(LOCAL_ONLY_PREFIX):
            raise ValueError("a local-only- value works only with DEBUG=true; set your own value")
        return value

    @model_validator(mode="after")
    def require_consistent_timings(self) -> Self:
        if self.heartbeat_timeout_seconds <= self.heartbeat_interval_seconds:
            raise ValueError("HEARTBEAT_TIMEOUT_SECONDS must exceed HEARTBEAT_INTERVAL_SECONDS")
        if self.listener_backoff_initial_seconds > self.listener_backoff_max_seconds:
            raise ValueError(
                "LISTENER_BACKOFF_INITIAL_SECONDS must not exceed LISTENER_BACKOFF_MAX_SECONDS"
            )
        if not (
            self.task_deadline_seconds
            < self.task_soft_time_limit_seconds
            < self.task_time_limit_seconds
            < self.broker_visibility_timeout_seconds
        ):
            raise ValueError(
                "TASK_DEADLINE_SECONDS, TASK_SOFT_TIME_LIMIT_SECONDS, TASK_TIME_LIMIT_SECONDS "
                "and BROKER_VISIBILITY_TIMEOUT_SECONDS must increase in that order"
            )
        if not (
            self.slow_task_deadline_seconds
            < self.slow_task_soft_time_limit_seconds
            < self.slow_task_time_limit_seconds
            < self.broker_visibility_timeout_seconds
        ):
            raise ValueError(
                "SLOW_TASK_DEADLINE_SECONDS, SLOW_TASK_SOFT_TIME_LIMIT_SECONDS, "
                "SLOW_TASK_TIME_LIMIT_SECONDS and BROKER_VISIBILITY_TIMEOUT_SECONDS must "
                "increase in that order"
            )
        if self.board_retry_interval_seconds > self.board_refresh_interval_seconds:
            raise ValueError(
                "BOARD_RETRY_INTERVAL_SECONDS must not exceed BOARD_REFRESH_INTERVAL_SECONDS"
            )
        if self.board_refresh_lease_seconds <= self.slow_task_time_limit_seconds:
            raise ValueError("BOARD_REFRESH_LEASE_SECONDS must exceed SLOW_TASK_TIME_LIMIT_SECONDS")
        if self.resume_reading_lease_seconds <= self.slow_task_time_limit_seconds:
            raise ValueError(
                "RESUME_READING_LEASE_SECONDS must exceed SLOW_TASK_TIME_LIMIT_SECONDS"
            )
        if self.resume_reading_retry_seconds > self.resume_reading_wait_seconds:
            raise ValueError(
                "RESUME_READING_RETRY_SECONDS must not exceed RESUME_READING_WAIT_SECONDS"
            )
        if self.skill_match_lease_seconds <= self.task_time_limit_seconds:
            raise ValueError("SKILL_MATCH_LEASE_SECONDS must exceed TASK_TIME_LIMIT_SECONDS")
        parse_seconds = ResumeLimits().timeout_seconds
        # Reading a resume asks the model for the order of unclear pages, the facts, and the items
        # of the lists.
        longest_reading = parse_seconds + 3 * self.llm_timeout_seconds
        if self.llm_model and longest_reading >= self.slow_task_deadline_seconds:
            raise ValueError(
                "SLOW_TASK_DEADLINE_SECONDS must exceed three times LLM_TIMEOUT_SECONDS plus the "
                f"{parse_seconds:g} seconds that reading a resume file may take"
            )
        # A scan is opened twice, then copied page by page before the facts and the items.
        page_count = self.resume_picture_max_pages
        longest_copying = 2 * parse_seconds + (page_count + 2) * self.llm_timeout_seconds
        if self.llm_vision_model and longest_copying >= self.slow_task_deadline_seconds:
            raise ValueError(
                "with LLM_VISION_MODEL set, SLOW_TASK_DEADLINE_SECONDS must exceed "
                "LLM_TIMEOUT_SECONDS times two more than RESUME_PICTURE_MAX_PAGES, plus "
                f"{2 * parse_seconds:g} seconds"
            )
        if self.feed_timeout_seconds >= self.slow_task_deadline_seconds:
            raise ValueError("FEED_TIMEOUT_SECONDS must be below SLOW_TASK_DEADLINE_SECONDS")
        return self

    @model_validator(mode="after")
    def require_time_for_a_workday_site(self) -> Self:
        # A job that is asked for just before the time is up may still take the whole timeout.
        longest_details = self.workday_details_seconds + self.feed_timeout_seconds
        if longest_details >= self.slow_task_deadline_seconds:
            raise ValueError(
                "SLOW_TASK_DEADLINE_SECONDS must exceed WORKDAY_DETAILS_SECONDS plus "
                "FEED_TIMEOUT_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def require_time_for_an_application_form(self) -> Self:
        if self.application_form_timeout_seconds >= self.task_deadline_seconds:
            raise ValueError("APPLICATION_FORM_TIMEOUT_SECONDS must be below TASK_DEADLINE_SECONDS")
        if self.application_form_lease_seconds <= self.task_time_limit_seconds:
            raise ValueError("APPLICATION_FORM_LEASE_SECONDS must exceed TASK_TIME_LIMIT_SECONDS")
        return self

    @model_validator(mode="after")
    def require_a_whole_contact_lookup(self) -> Self:
        if (self.contact_lookup_provider is None) != (self.contact_lookup_api_key is None):
            raise ValueError("CONTACT_LOOKUP_PROVIDER and CONTACT_LOOKUP_API_KEY go together")
        return self

    @model_validator(mode="after")
    def require_time_for_an_email_to_a_recruiter(self) -> Self:
        longest = self.recruiter_email_timeout_seconds + 2 * self.smtp_timeout_seconds
        if self.encryption_keys and longest >= self.slow_task_deadline_seconds:
            raise ValueError(
                "SLOW_TASK_DEADLINE_SECONDS must exceed RECRUITER_EMAIL_TIMEOUT_SECONDS plus "
                "twice SMTP_TIMEOUT_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def require_time_for_an_alert(self) -> Self:
        if self.push_timeout_seconds >= self.task_deadline_seconds:
            raise ValueError("PUSH_TIMEOUT_SECONDS must be below TASK_DEADLINE_SECONDS")
        if self.alert_lease_seconds <= self.task_time_limit_seconds:
            raise ValueError("ALERT_LEASE_SECONDS must exceed TASK_TIME_LIMIT_SECONDS")
        return self

    @model_validator(mode="after")
    def require_consistent_applications(self) -> Self:
        if self.application_lease_seconds <= self.slow_task_time_limit_seconds:
            raise ValueError("APPLICATION_LEASE_SECONDS must exceed SLOW_TASK_TIME_LIMIT_SECONDS")
        if self.application_retry_seconds > self.application_wait_seconds:
            raise ValueError("APPLICATION_RETRY_SECONDS must not exceed APPLICATION_WAIT_SECONDS")
        return self

    @model_validator(mode="after")
    def require_consistent_posting_readings(self) -> Self:
        if self.posting_reading_lease_seconds <= self.slow_task_time_limit_seconds:
            raise ValueError(
                "POSTING_READING_LEASE_SECONDS must exceed SLOW_TASK_TIME_LIMIT_SECONDS"
            )
        if self.posting_reading_retry_seconds > self.posting_reading_wait_seconds:
            raise ValueError(
                "POSTING_READING_RETRY_SECONDS must not exceed POSTING_READING_WAIT_SECONDS"
            )
        return self

    @property
    def company_limit(self) -> CompanyLimit:
        return CompanyLimit(
            applications=self.applications_per_company, days=self.company_limit_days
        )

    @property
    def browsers_in_use(self) -> tuple[BrowserKind, ...]:
        """Whatever fills in the pages, a person who takes over sees them in Chromium."""
        return tuple(dict.fromkeys((self.browser_provider, "chromium")))

    @model_validator(mode="after")
    def require_room_for_a_browser_session(self) -> Self:
        if not (
            self.browser_task_deadline_seconds
            < self.browser_task_soft_time_limit_seconds
            < self.browser_task_time_limit_seconds
            < self.broker_visibility_timeout_seconds
        ):
            raise ValueError(
                "BROWSER_TASK_DEADLINE_SECONDS, BROWSER_TASK_SOFT_TIME_LIMIT_SECONDS, "
                "BROWSER_TASK_TIME_LIMIT_SECONDS and BROKER_VISIBILITY_TIMEOUT_SECONDS must "
                "increase in that order"
            )
        # The client starts, the browser is connected to and, at the end, asked whether it lives.
        longest_session = self.browser_session_seconds + 3 * self.browser_connect_timeout_seconds
        if longest_session >= self.browser_task_deadline_seconds:
            raise ValueError(
                "BROWSER_TASK_DEADLINE_SECONDS must exceed BROWSER_SESSION_SECONDS plus three "
                "times BROWSER_CONNECT_TIMEOUT_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def require_a_submission_to_outlast_its_task(self) -> Self:
        if self.submission_lease_seconds <= self.browser_task_time_limit_seconds:
            raise ValueError("SUBMISSION_LEASE_SECONDS must exceed BROWSER_TASK_TIME_LIMIT_SECONDS")
        # The page, its form, the resume, the button and the answer each may take that long.
        if 5 * self.application_page_load_seconds >= self.browser_session_seconds:
            raise ValueError(
                "BROWSER_SESSION_SECONDS must exceed five times APPLICATION_PAGE_LOAD_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def require_a_look_before_absence_is_certain(self) -> Self:
        if self.live_view_quiet_seconds >= self.live_view_absence_seconds:
            raise ValueError("LIVE_VIEW_ABSENCE_SECONDS must exceed LIVE_VIEW_QUIET_SECONDS")
        return self

    @model_validator(mode="after")
    def require_looser_sign_in_limits(self) -> Self:
        if self.login_max_attempts > min(
            self.login_account_max_attempts, self.login_address_max_attempts
        ):
            raise ValueError(
                "LOGIN_ACCOUNT_MAX_ATTEMPTS and LOGIN_ADDRESS_MAX_ATTEMPTS must not be below "
                "LOGIN_MAX_ATTEMPTS"
            )
        return self

    @model_validator(mode="after")
    def require_complete_mail_settings(self) -> Self:
        if not any(name.startswith("smtp_") for name in self.model_fields_set):
            if self.confirms_addresses:
                raise ValueError(
                    "accounts are confirmed by email in production: set SMTP_HOST and SMTP_FROM"
                )
            return self
        required: dict[str, object] = {"SMTP_HOST": self.smtp_host, "SMTP_FROM": self.smtp_from}
        if self.smtp_username is not None or self.smtp_password is not None:
            required |= {
                "SMTP_USERNAME": self.smtp_username,
                "SMTP_PASSWORD": self.smtp_password,
            }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            raise ValueError(
                f"email is partly set up: also set {', '.join(missing)}, "
                "or remove every SMTP_ variable"
            )
        return self

    @model_validator(mode="after")
    def require_time_for_an_account_email(self) -> Self:
        if self.smtp_host and self.smtp_timeout_seconds >= self.task_deadline_seconds:
            raise ValueError("SMTP_TIMEOUT_SECONDS must be below TASK_DEADLINE_SECONDS")
        if self.account_email_lease_seconds <= self.task_time_limit_seconds:
            raise ValueError("ACCOUNT_EMAIL_LEASE_SECONDS must exceed TASK_TIME_LIMIT_SECONDS")
        return self

    @model_validator(mode="after")
    def require_complete_push_settings(self) -> Self:
        if (self.vapid_private_key is None) != (self.vapid_contact_email is None):
            absent = "PRIVATE_KEY" if self.vapid_private_key is None else "CONTACT_EMAIL"
            raise ValueError(
                f"alerts are partly set up: also set VAPID_{absent}, "
                "or remove VAPID_PRIVATE_KEY and VAPID_CONTACT_EMAIL"
            )
        return self

    @model_validator(mode="after")
    def require_usable_models(self) -> Self:
        used = [("LLM", self.llm_structured_output_method, choice) for choice in self.chat_models()]
        if vision := self.vision_model():
            used.append(("LLM_VISION", self.llm_vision_structured_output_method, vision))
        for prefix, method, choice in used:
            if method == "json_mode" and choice.provider in PROVIDERS_WITHOUT_JSON_MODE:
                raise ValueError(
                    f"{prefix}_STRUCTURED_OUTPUT_METHOD=json_mode is not supported "
                    f"by {choice.provider}"
                )
        return self

    def chat_models(self) -> tuple[ModelChoice, ...]:
        primary = _model_choice("LLM", self.llm_model, self.llm_api_key, self.llm_base_url)
        fallback = _model_choice(
            "LLM_FALLBACK",
            self.llm_fallback_model,
            self.llm_fallback_api_key,
            self.llm_fallback_base_url,
        )
        if fallback and not primary:
            raise ValueError("LLM_MODEL must be set when LLM_FALLBACK_MODEL is")
        return tuple(choice for choice in (primary, fallback) if choice)

    def vision_model(self) -> ModelChoice | None:
        choice = _model_choice(
            "LLM_VISION", self.llm_vision_model, self.llm_vision_api_key, self.llm_vision_base_url
        )
        if choice and not self.llm_model:
            raise ValueError("LLM_MODEL must be set when LLM_VISION_MODEL is")
        return choice

    def for_pictures(self) -> Self:
        """The same settings with the vision model as the only one."""
        return self.model_copy(
            update={
                "llm_model": self.llm_vision_model,
                "llm_api_key": self.llm_vision_api_key,
                "llm_base_url": self.llm_vision_base_url,
                "llm_fallback_model": None,
                "llm_fallback_api_key": None,
                "llm_fallback_base_url": None,
                "llm_structured_output_method": self.llm_vision_structured_output_method,
            }
        )

    @property
    def live_view_open_seconds(self) -> float:
        """Leaves time for an answer of the employer to what is sent in the last moment."""
        return self.browser_session_seconds - 2 * self.application_page_load_seconds

    @property
    def open_sign_up(self) -> bool:
        if self.sign_up is None:
            return self.debug
        return self.sign_up == "open"

    @property
    def confirms_addresses(self) -> bool:
        return not self.debug

    @property
    def needs_setup_code(self) -> bool:
        """A server that strangers can reach must not give its only account to the fastest."""
        return self.confirms_addresses and not self.open_sign_up

    @property
    def secure_cookies(self) -> bool:
        if self.session_cookie_secure is None:
            return not self.debug
        return self.session_cookie_secure


def describe_problem(problem: ErrorDetails) -> str:
    match problem["type"]:
        case "bool_parsing" | "bool_type":
            return "use true or false"
        case "too_short":
            return f"use at least {problem.get('ctx', {}).get('min_length')} characters"
        case _:
            return problem["msg"].removeprefix("Value error, ")


def _host(authority: str) -> str:
    return re.sub(r":[0-9]+$", "", authority)


def _model_choice(
    prefix: str, model: str | None, api_key: SecretStr | None, base_url: str | None
) -> ModelChoice | None:
    if model:
        return ModelChoice.from_variables(prefix, model, api_key, base_url)
    if api_key or base_url:
        raise ValueError(f"{prefix}_MODEL must be set when {prefix}_API_KEY or _BASE_URL is")
    return None


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as error:
        problems = [
            f"  {'.'.join(str(part) for part in item['loc']).upper() or 'SETTINGS'}: "
            f"{describe_problem(item)}"
            for item in error.errors(include_url=False, include_input=False)
        ]
        raise ConfigurationError("\n".join(["Invalid configuration:", *problems])) from None
