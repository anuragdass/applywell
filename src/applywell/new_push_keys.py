import sys

from applywell.schemas.push import new_vapid_private_key


def main() -> None:
    sys.stderr.write("Keep this key secret. Put the line in .env, and set VAPID_CONTACT_EMAIL.\n")
    sys.stdout.write(f"VAPID_PRIVATE_KEY='{new_vapid_private_key()}'\n")


if __name__ == "__main__":
    main()
