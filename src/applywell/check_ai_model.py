import sys

INTERRUPTED_EXIT_STATUS = 130


def main() -> None:
    try:
        # Imported here so that Ctrl-C during these slow imports is answered too.
        import asyncio  # noqa: PLC0415
        import logging  # noqa: PLC0415

        from applywell.services.model_check import check  # noqa: PLC0415
        from applywell.startup import settings_or_exit  # noqa: PLC0415

        settings = settings_or_exit()
        # Library logs and warnings can quote a provider or an answer; only our sentences are shown.
        logging.captureWarnings(True)
        logging.disable()
        status = asyncio.run(check(settings))
    except KeyboardInterrupt:
        sys.stderr.write("\nThe check was stopped before it finished.\n")
        sys.exit(INTERRUPTED_EXIT_STATUS)
    sys.exit(status)


if __name__ == "__main__":
    main()
