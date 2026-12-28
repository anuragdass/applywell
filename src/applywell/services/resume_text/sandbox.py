# zipfile loads this codec on first use, which is after new files can no longer be opened.
import encodings.cp437  # noqa: F401
import math
import resource
import signal
import sys
from collections.abc import Callable, Mapping
from typing import Final

from applywell.schemas.resumes import (
    ResumeFault,
    ResumeLimits,
    ResumePictures,
    ResumeProblem,
    ResumeRejection,
    ResumeText,
)
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.extraction import extract_resume
from applywell.services.resume_text.jobs import SandboxJob
from applywell.services.resume_text.pictures import take_pictures

type Result = ResumeText | ResumePictures

JOBS: Final[Mapping[SandboxJob, Callable[[bytes, ResumeLimits], Result]]] = {
    SandboxJob.TEXT: extract_resume,
    SandboxJob.PICTURES: take_pictures,
}


def confine(limits: ResumeLimits) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (limits.memory_bytes, limits.memory_bytes))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    # No new files or sockets, should a hostile file take over the native parser.
    resource.setrlimit(resource.RLIMIT_NOFILE, (0, 0))
    # Ends this process even if the parent was killed before it could.
    signal.alarm(math.ceil(limits.timeout_seconds) + 1)


def reply_to(
    job: SandboxJob, data: bytes, limits: ResumeLimits
) -> Result | ResumeRejection | ResumeFault:
    try:
        return JOBS[job](data, limits)
    except ResumeTextError as error:
        return ResumeRejection(problem=error.problem)
    except MemoryError:
        return ResumeRejection(problem=ResumeProblem.TOO_LARGE)
    except Exception as error:
        # Only the type is passed on: the message may quote the resume.
        return ResumeFault(error_type=type(error).__name__)


def main() -> None:
    job = SandboxJob(sys.argv[1])
    limits = ResumeLimits.model_validate_json(sys.argv[2])
    confine(limits)
    sys.stdout.write(reply_to(job, sys.stdin.buffer.read(), limits).model_dump_json())


if __name__ == "__main__":
    main()
