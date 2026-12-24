import asyncio
import contextlib
import logging
import signal
import sys

from pydantic import ConfigDict, TypeAdapter, ValidationError

from applywell.schemas.resumes import (
    ResumeFault,
    ResumeLimits,
    ResumeProblem,
    ResumeRejection,
    ResumeText,
)
from applywell.services.resume_text.errors import ResumeReaderError, ResumeTextError

SANDBOX_MODULE = "applywell.services.resume_text.sandbox"
DEFAULT_LIMITS = ResumeLimits()

logger = logging.getLogger(__name__)

_REPLY: TypeAdapter[ResumeText | ResumeRejection | ResumeFault] = TypeAdapter(
    ResumeText | ResumeRejection | ResumeFault, config=ConfigDict(hide_input_in_errors=True)
)
_PROBLEMS_BY_EXIT_STATUS = {
    # The kernel kills for memory, and PDFium aborts itself when an allocation fails.
    -signal.SIGKILL: ResumeProblem.TOO_LARGE,
    -signal.SIGABRT: ResumeProblem.TOO_LARGE,
    -signal.SIGALRM: ResumeProblem.TOOK_TOO_LONG,
    -signal.SIGSEGV: ResumeProblem.DAMAGED,
    -signal.SIGBUS: ResumeProblem.DAMAGED,
    -signal.SIGILL: ResumeProblem.DAMAGED,
    -signal.SIGTRAP: ResumeProblem.DAMAGED,
}


async def read_resume(data: bytes, limits: ResumeLimits = DEFAULT_LIMITS) -> ResumeText:
    if not data:
        raise ResumeTextError(ResumeProblem.DAMAGED)
    if len(data) > limits.max_bytes:
        raise ResumeTextError(ResumeProblem.TOO_LARGE)
    output = await _run_sandbox(data, limits)
    try:
        reply = _REPLY.validate_json(output)
    except ValidationError:
        raise _reader_fault("invalid reply") from None
    match reply:
        case ResumeRejection():
            raise ResumeTextError(reply.problem)
        case ResumeFault():
            raise _reader_fault(reply.error_type)
        case ResumeText():
            return reply


def _reader_fault(reason: str) -> ResumeReaderError:
    logger.error("The resume reader failed: %s", reason)
    return ResumeReaderError(reason)


async def _run_sandbox(data: bytes, limits: ResumeLimits) -> bytes:
    # A separate process, because only a process can be stopped mid-parse and capped in memory.
    # subprocess, unlike multiprocessing, is also allowed inside Celery's daemonic children.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        "-m",
        SANDBOX_MODULE,
        limits.model_dump_json(),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={},
    )
    try:
        async with asyncio.timeout(limits.timeout_seconds):
            output, _ = await process.communicate(data)
    except TimeoutError:
        raise ResumeTextError(ResumeProblem.TOOK_TOO_LONG) from None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode == 0:
        return output
    if problem := _PROBLEMS_BY_EXIT_STATUS.get(process.returncode or 0):
        raise ResumeTextError(problem)
    raise _reader_fault(f"exit status {process.returncode}")
