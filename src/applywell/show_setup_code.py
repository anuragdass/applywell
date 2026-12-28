import sys

from applywell.services.setup_code import setup_code
from applywell.startup import settings_or_exit


def main() -> None:
    settings = settings_or_exit()
    if not settings.needs_setup_code:
        sys.exit("No setup code is needed: anyone who can open the dashboard may sign up.")
    sys.stdout.write(f"{setup_code(settings.secret_key)}\n")


if __name__ == "__main__":
    main()
