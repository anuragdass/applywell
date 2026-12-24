import logging
import sys

from applywell.ambient import forget_ambient_ai_variables
from applywell.config import ConfigurationError, Settings, load_settings
from applywell.logs import configure_logging

logger = logging.getLogger(__name__)


def settings_or_exit() -> Settings:
    forget_ambient_ai_variables()
    try:
        settings = load_settings()
    except ConfigurationError as error:
        sys.exit(str(error))
    configure_logging(settings.log_level)
    return settings


def main() -> None:
    settings = settings_or_exit()
    logger.info(
        "Running in %s",
        "local mode (DEBUG=true), for this machine only" if settings.debug else "production mode",
    )


if __name__ == "__main__":
    main()
