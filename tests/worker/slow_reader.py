"""Makes the first parse of a worker's life stand still, so that it can be killed there."""

import asyncio
import os

import pytest

from applywell.schemas.resumes import ResumeText
from applywell.services import resume_reading
from applywell.services.resume_text.reader import read_resume
from tests.worker.redis_client import redis_client


async def _stall_once(data: bytes) -> ResumeText:
    client = redis_client()
    client.set("parse:pid", os.getpid())
    if client.incr("parse:calls") == 1:
        await asyncio.sleep(60)
    return await read_resume(data)


pytest.MonkeyPatch().setattr(resume_reading, "read_resume", _stall_once)
