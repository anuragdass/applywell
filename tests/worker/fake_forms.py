import os
import time

import httpx2

from applywell.worker import runtime
from tests.clients.test_greenhouse_form import application, field, question
from tests.worker.redis_client import redis_client


async def answer(request: httpx2.Request) -> httpx2.Response:
    board = request.url.path.split("/")[-3]
    client = redis_client()
    read = client.incr(f"form:{board}:reads")
    client.set(f"form:{board}:pid", os.getpid())
    if board == "blocking-once" and read == 1:
        time.sleep(30)  # noqa: ASYNC251
    if board == "gone":
        return httpx2.Response(404, content=b"private words from the job board")
    return httpx2.Response(200, json=application(question("Favourite tree?", field("tree"))))


async def open_fake_http_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(answer))


runtime.open_http_client = open_fake_http_client
