"""A parse with a defect whose message quotes the resume."""

import pytest

from applywell.schemas.resumes import ResumeText
from applywell.services import resume_reading
from tests.services.reading_samples import LINES


async def _break(data: bytes) -> ResumeText:
    raise KeyError(LINES[0])


pytest.MonkeyPatch().setattr(resume_reading, "read_resume", _break)
