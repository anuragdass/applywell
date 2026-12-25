import logging


class ClientAddressFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn's access line starts with the client's address.
        if isinstance(record.args, tuple):
            record.args = ("-", *record.args[1:])
        return True


client_address_filter = ClientAddressFilter()
