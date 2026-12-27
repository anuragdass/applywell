"""Makes the first run of a worker's life stand still, so that it can be killed there."""

import asyncio
import os
from uuid import UUID

import pytest

from applywell.db.connection import Database
from applywell.schemas.skills import SkillMatches
from applywell.services import skill_matching
from tests.worker.redis_client import redis_client

_find = skill_matching.find_skill_matches


async def _stall_once(account_id: UUID, *, database: Database, max_searches: int) -> SkillMatches:
    client = redis_client()
    client.set("matching:pid", os.getpid())
    if client.incr("matching:calls") == 1:
        await asyncio.sleep(3)
    return await _find(account_id, database=database, max_searches=max_searches)


pytest.MonkeyPatch().setattr(skill_matching, "find_skill_matches", _stall_once)
