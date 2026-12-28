"""A preparation of an interview with a defect."""

from datetime import date

import pytest

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.schemas.interviews import InterviewClaim
from applywell.worker import interview_tasks


async def _break(
    claim: InterviewClaim, *, today: date, database: Database, settings: Settings
) -> None:
    raise KeyError("private words")


pytest.MonkeyPatch().setattr(interview_tasks, "prepare_interview", _break)
