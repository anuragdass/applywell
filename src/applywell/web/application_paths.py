from typing import Final

from applywell.schemas.applications import WantedApplication

APPLICATIONS_PATH: Final = "/applications"
INSIGHTS_PATH: Final = f"{APPLICATIONS_PATH}/insights"
APPLICATION_PATH: Final = f"{APPLICATIONS_PATH}/{{job_id}}"
LIVE_PATH: Final = f"{APPLICATION_PATH}/live"
RESUME_CHOICE_PATH: Final = f"{APPLICATION_PATH}/resume"
RESUME_FILE_PATH: Final = f"{APPLICATION_PATH}/resume.pdf"
INTERVIEW_PATH: Final = f"{APPLICATION_PATH}/interview"
EMAIL_PATH: Final = f"{APPLICATION_PATH}/email"


def application_path(application: WantedApplication) -> str:
    return APPLICATION_PATH.format(job_id=application.posting_id)


def resume_choice_path(application: WantedApplication) -> str:
    return RESUME_CHOICE_PATH.format(job_id=application.posting_id)


def resume_file_path(application: WantedApplication) -> str:
    return RESUME_FILE_PATH.format(job_id=application.posting_id)


def interview_path(application: WantedApplication) -> str:
    return INTERVIEW_PATH.format(job_id=application.posting_id)


def live_path(application: WantedApplication) -> str:
    return LIVE_PATH.format(job_id=application.posting_id)
