"""Makes every comparison break on an error that quotes the profile."""

from collections.abc import Sequence
from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.requirements import PostingRequirements
from applywell.services import posting_comparison

_QUOTED = "Hillside College"


async def _break(
    session: AsyncSession,
    readings: Sequence[PostingRequirements],
    confirmed: Sequence[ConfirmedFact],
    today: date,
) -> tuple[bool, ...]:
    raise KeyError(_QUOTED)


pytest.MonkeyPatch().setattr(posting_comparison, "find_ruled_out", _break)
