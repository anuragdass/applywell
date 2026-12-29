from dataclasses import dataclass, replace
from typing import Literal, assert_never

from applywell import PRODUCT_NAME
from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.schemas.scans import ScanReading
from applywell.schemas.stored_resumes import (
    ReadingFailure,
    ResumeFailure,
    ResumeState,
    ResumeSummary,
)
from applywell.services.time_in_words import wait_in_words
from applywell.web.file_rules import RESUME_FILE
from applywell.web.middleware.body_limit import UploadRefusal, UploadRefusedError

NO_FILE = "Choose a file first."
ONE_FILE = "Send one file at a time."
UNRECEIVED = (
    "The file could not be received. Choose one file, give it a shorter name if its name is "
    "very long, and send it again."
)

REPLACED_MEANWHILE = (
    "Your resume was replaced meanwhile, so nothing was removed. The new file is shown here."
)
NOT_READ_REPLACED = (
    "Your resume was replaced meanwhile, so nothing was read again. The new file is shown here."
)
NOT_READ_REMOVED = "Your resume was removed meanwhile, so nothing was read again."
NOT_READ_OUTDATED = (
    "This page was out of date, so nothing was read again. Your resume is shown here as it is now."
)
READ_AGAIN = "Read it again"
READ_AGAIN_SAYS = (
    "Reading it again keeps what you confirmed and replaces what you have not confirmed yet."
)
NOT_READ_OTHER_RECIPIENT = (
    "The AI service that reads pictures has changed, so nothing was sent. "
    "It is named here as it is now."
)
READ_AGAIN_NOT_COUNTED = "Reading it again could not be started. Try again in a moment."
_TO_TRY_AGAIN = f"Choose “{READ_AGAIN}” to try once more."


@dataclass(frozen=True)
class SendWords:
    label: str
    button: str
    variant: Literal["primary", "secondary"]


FIRST_FILE = SendWords("Resume", "Send and continue", "primary")
ADDED_FILE = SendWords("Resume", "Send", "primary")
NEW_FILE = SendWords("New resume", "Send new resume", "secondary")
ONLY_WAY_ON = replace(NEW_FILE, variant="primary")

STATE_SENTENCES: dict[ResumeState, str] = {
    ResumeState.WAITING: (
        "Waiting to be read. This can take a while. You do not need to send it again or wait here."
    ),
    ResumeState.BEING_READ: "Being read now.",
    ResumeState.READ: f"{PRODUCT_NAME} has read it.",
    ResumeState.FAILED: f"{PRODUCT_NAME} could not read it.",
}


def failure_sentence(failure: ResumeFailure) -> str:
    if isinstance(failure, ResumeProblem):
        return _file_problem_sentence(failure)
    return _reading_failure_sentence(failure)


def _file_problem_sentence(problem: ResumeProblem) -> str:
    match problem:
        case ResumeProblem.UNSUPPORTED_TYPE:
            sentence = RESUME_FILE.wrong_kind
        case ResumeProblem.LEGACY_WORD:
            sentence = (
                "This is an old Word (.doc) file. Open it, save it as .docx or PDF, and send that."
            )
        case ResumeProblem.TOO_LARGE:
            sentence = RESUME_FILE.too_large
        case ResumeProblem.TOO_MANY_PAGES:
            pages = ResumeLimits().max_pages
            sentence = f"The file is too long. Send a version of {pages} pages or fewer."
        case ResumeProblem.ENCRYPTED:
            sentence = "The file is protected by a password. Save a copy without one and send that."
        case ResumeProblem.DAMAGED:
            sentence = (
                "The file is damaged or incomplete. "
                "Open it, save it again as PDF or .docx, and send that."
            )
        case ResumeProblem.NO_TEXT:
            sentence = (
                "There is no text to read in the file, as with a scan or a photo. "
                "Send a file in which you can select the words."
            )
        case ResumeProblem.TOOK_TOO_LONG:
            sentence = (
                "Opening the file took too long. Save it again as a simple PDF and send that."
            )
        case _:
            assert_never(problem)
    return sentence


def _reading_failure_sentence(failure: ReadingFailure) -> str:
    match failure:
        case ReadingFailure.TOO_LONG_FOR_AI:
            sentence = "The resume is too long for the AI model. Send a shorter version."
        case ReadingFailure.NO_FACTS_FOUND:
            sentence = (
                "Nothing about you or your work was found in the file. "
                "Check that it is your resume, or send another version."
            )
        case ReadingFailure.AI_UNUSABLE:
            sentence = f"The AI model did not give a usable answer. {_TO_TRY_AGAIN}"
        case ReadingFailure.INTERRUPTED_TOO_OFTEN:
            sentence = f"Reading was interrupted too many times. {_TO_TRY_AGAIN}"
        case ReadingFailure.READING_TIMED_OUT:
            sentence = f"Reading it took longer than allowed. {_TO_TRY_AGAIN}"
        case ReadingFailure.INTERNAL_ERROR:
            sentence = (
                f"Something went wrong inside {PRODUCT_NAME}, not with your file. {_TO_TRY_AGAIN}"
            )
        case _:
            assert_never(failure)
    return sentence


def state_sentence(resume: ResumeSummary) -> str:
    sentence = STATE_SENTENCES[resume.state]
    return f"{sentence} {failure_sentence(resume.failure)}" if resume.failure else sentence


def scan_sentence(scan: ScanReading) -> str:
    """What is sent to whom, before the person allows it."""
    pages = "one page" if scan.max_pages == 1 else f"up to {scan.max_pages} pages"
    return (
        f"{PRODUCT_NAME} can still read it from pictures of its pages, for {pages}. "
        f"The pictures go to {scan.recipient}, the AI service set up for this. They show "
        "everything on the page, also a photo, your address or your date of birth."
    )


def too_many_sentence(wait_seconds: float) -> str:
    wait = wait_in_words(wait_seconds)
    return f"Too many files have been sent or read again. Try again in {wait}."


def refusal_sentence(refused: UploadRefusedError) -> str:
    match refused.refusal:
        case UploadRefusal.BUSY:
            return f"{PRODUCT_NAME} is busy with other files. Choose your file again in a moment."
        case UploadRefusal.TOO_MANY:
            return too_many_sentence(refused.retry_after_seconds or 0)
        case UploadRefusal.NOT_COUNTED:
            return "The file was not saved. Choose it again in a moment."
        case UploadRefusal.TOO_LARGE:
            return RESUME_FILE.too_large
        case UploadRefusal.TOO_SLOW:
            return "The file took too long to arrive. Choose it again on a faster connection."
