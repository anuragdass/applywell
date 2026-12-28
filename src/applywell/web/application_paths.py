from typing import Final

from applywell.schemas.applications import WantedApplication

APPLICATIONS_PATH: Final = "/applications"
APPLICATION_PATH: Final = f"{APPLICATIONS_PATH}/{{job_id}}"
LIVE_PATH: Final = f"{APPLICATION_PATH}/live"


def application_path(application: WantedApplication) -> str:
    return APPLICATION_PATH.format(job_id=application.posting_id)


def live_path(application: WantedApplication) -> str:
    return LIVE_PATH.format(job_id=application.posting_id)
