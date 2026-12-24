from collections.abc import AsyncGenerator
from dataclasses import dataclass

import httpx2


@dataclass(frozen=True)
class Received:
    event: str
    id: str | None


async def server_sent_events(response: httpx2.Response) -> AsyncGenerator[Received]:
    fields: dict[str, str] = {}
    async for line in response.aiter_lines():
        if line and not line.startswith(":"):
            name, _, value = line.partition(": ")
            fields[name] = value
        elif not line and "event" in fields:
            yield Received(fields["event"], fields.get("id"))
            fields = {}
