"""Makes every choice of autopilot break on an error that quotes the profile."""

from datetime import date
from uuid import UUID

import pytest

from applywell.db.connection import Database
from applywell.schemas.open_jobs import ShownJob
from applywell.services import autopilot_choice

_QUOTED = "Hillside College"


async def _break(
    account_id: UUID, *, today: date, limit: int, database: Database
) -> tuple[ShownJob, ...]:
    raise KeyError(_QUOTED)


pytest.MonkeyPatch().setattr(autopilot_choice, "read_best_fits", _break)
