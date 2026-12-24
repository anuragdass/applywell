import pytest

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text import ResumeTextError, read_resume
from applywell.services.resume_text.reader import DEFAULT_LIMITS


async def assert_refused(
    data: bytes, problem: ResumeProblem, limits: ResumeLimits = DEFAULT_LIMITS
) -> None:
    with pytest.raises(ResumeTextError) as refusal:
        await read_resume(data, limits)
    assert refusal.value.problem is problem
    assert str(refusal.value) == problem.value
