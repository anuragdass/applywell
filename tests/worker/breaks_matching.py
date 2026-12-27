"""Makes every run break on an error that quotes a skill."""

from uuid import UUID

import pytest

from applywell.db.connection import Database
from applywell.schemas.skills import SkillMatches
from applywell.services import skill_matching
from tests.worker.redis_client import redis_client

_QUOTED = "Espalier pruning"


async def _break(account_id: UUID, *, database: Database, max_searches: int) -> SkillMatches:
    redis_client().incr("matching:calls")
    raise KeyError(_QUOTED)


pytest.MonkeyPatch().setattr(skill_matching, "find_skill_matches", _break)
