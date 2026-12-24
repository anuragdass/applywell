import sys

from job_agent.config import ConfigurationError, Settings, load_settings
from job_agent.logs import configure_logging


def settings_or_exit() -> Settings:
    try:
        settings = load_settings()
    except ConfigurationError as error:
        sys.exit(str(error))
    configure_logging(settings.log_level)
    return settings


if __name__ == "__main__":
    settings_or_exit()
