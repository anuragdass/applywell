from urllib.parse import quote

from applywell.config import Settings


def broker_url(settings: Settings) -> str:
    password = quote(settings.redis_password.get_secret_value(), safe="")
    return f"redis://:{password}@{settings.redis_host}:{settings.redis_port}/0"


def broker_transport_options(settings: Settings) -> dict[str, float]:
    return {
        "visibility_timeout": settings.broker_visibility_timeout_seconds,
        "socket_timeout": settings.redis_timeout_seconds,
        "socket_connect_timeout": settings.redis_timeout_seconds,
    }
