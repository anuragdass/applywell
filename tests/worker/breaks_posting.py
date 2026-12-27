"""A reading of a posting with a defect."""

import pytest

from applywell.config import Settings
from applywell.schemas.requirements import PostingRequirements
from applywell.services import posting_reading


async def _break(title: str, description: str, settings: Settings) -> PostingRequirements:
    raise KeyError(title)


pytest.MonkeyPatch().setattr(posting_reading, "extract_posting_requirements", _break)
