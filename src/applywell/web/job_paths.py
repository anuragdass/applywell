from typing import Final
from uuid import UUID

JOBS_PATH: Final = "/jobs"
JOB_NEWS_PATH: Final = f"{JOBS_PATH}/news"
COMPANIES_PATH: Final = f"{JOBS_PATH}/companies"


def job_path(job_id: UUID) -> str:
    return f"{JOBS_PATH}/{job_id}"


def decision_path(job_id: UUID) -> str:
    return f"{job_path(job_id)}/decision"
