"""A parse that blocks the worker's event loop, where only the soft time limit reaches."""

import time

import pytest

from applywell.schemas.resumes import ResumeText
from applywell.services import resume_reading


async def _block(data: bytes) -> ResumeText:
    time.sleep(60)  # noqa: ASYNC251
    raise AssertionError("the soft time limit did not end the parse")


pytest.MonkeyPatch().setattr(resume_reading, "read_resume", _block)
