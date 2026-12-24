from job_agent.db.connection import Database
from job_agent.db.events import HEARTBEAT_CHANNEL, events_after, latest_event_id
from job_agent.web.live.broker import Broker, LiveMessage
from job_agent.web.live.presence import WorkerPresence


class EventFeed:
    def __init__(self, database: Database, broker: Broker, presence: WorkerPresence) -> None:
        self._database = database
        self._broker = broker
        self._presence = presence
        self._last_id: int | None = None

    def on_disconnect(self) -> None:
        self._presence.suspend()

    async def on_connect(self) -> None:
        self._presence.start()
        async with self._database.unit_of_work() as session:
            latest = await latest_event_id(session)
        self._last_id = latest if self._last_id is None else min(self._last_id, latest)
        await self._deliver_events_after(self._last_id)
        self._broker.publish(LiveMessage(event="refresh", id=self._last_id))

    async def on_notification(self, channel: str) -> None:
        if channel == HEARTBEAT_CHANNEL:
            self._presence.heartbeat()
        elif self._last_id is not None:
            await self._deliver_events_after(self._last_id)

    async def _deliver_events_after(self, last_id: int) -> None:
        async with self._database.unit_of_work() as session:
            events = await events_after(session, last_id)
        for event in events:
            self._broker.publish(LiveMessage(event="state", id=event.id))
            self._last_id = event.id
