"""A preparation of an application with a defect."""

import pytest

from applywell.graphs.application import PreparationContext
from applywell.schemas.applications import ApplicationClaim
from applywell.worker import application_tasks


async def _break(claim: ApplicationClaim, context: PreparationContext) -> None:
    raise KeyError("private words")


pytest.MonkeyPatch().setattr(application_tasks, "prepare_application", _break)
