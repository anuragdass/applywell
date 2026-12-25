import asyncio
import os
import time

import httpx2

from applywell.worker import runtime
from tests.job_feeds import greenhouse_job
from tests.worker.redis_client import redis_client


async def answer(request: httpx2.Request) -> httpx2.Response:
    board = request.url.path.split("/")[-2]
    client = redis_client()
    read = client.incr(f"feed:{board}:reads")
    client.set(f"feed:{board}:pid", os.getpid())
    if board == "blocking":
        time.sleep(30)  # noqa: ASYNC251
    if board == "stalls-once" and read == 1:
        await asyncio.sleep(7)
    if board == "stalls-always":
        await asyncio.sleep(7)
    if board == "slow":
        await asyncio.sleep(10)
    if board == "gone":
        return httpx2.Response(404, content=b"private words from the job board")
    return httpx2.Response(200, json={"jobs": [greenhouse_job(1)]})


async def open_fake_http_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(answer))


runtime.open_http_client = open_fake_http_client
