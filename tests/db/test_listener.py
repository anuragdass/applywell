from applywell.config import Settings
from applywell.db.listener import Listener


class IgnoringHandler:
    async def on_connect(self) -> None:
        return None

    async def on_notification(self, channel: str) -> None:
        return None

    def on_disconnect(self) -> None:
        return None


async def test_the_listening_connection_uses_the_keepalive_settings(settings: Settings) -> None:
    changed = settings.model_copy(
        update={
            "listener_keepalive_idle_seconds": 41,
            "listener_keepalive_interval_seconds": 7,
            "listener_keepalive_count": 9,
        }
    )
    listener = Listener(changed, "applywell-tests", (), IgnoringHandler())

    async with await listener._connect() as connection:
        parameters = connection.info.get_parameters()

    assert parameters["keepalives_idle"] == "41"
    assert parameters["keepalives_interval"] == "7"
    assert parameters["keepalives_count"] == "9"
