import logging


class PrivateAccessFilter(logging.Filter):
    """Uvicorn's access line is made of the client's address, the method and the path asked for."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            _, method, path, *rest = record.args
            # What follows the path can be the secret of a link from an email.
            record.args = ("-", method, str(path).partition("?")[0], *rest)
        return True


private_access_filter = PrivateAccessFilter()
