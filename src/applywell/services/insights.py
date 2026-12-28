"""How the applications of a person are going, in counts of what is recorded."""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, timedelta
from typing import Final
from uuid import UUID

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.insights import list_ended_submissions
from applywell.db.profile_facts import list_confirmed_facts
from applywell.schemas.insights import (
    AppliedBy,
    EndedSubmission,
    Insights,
    ShownByProfile,
    SkillCount,
)
from applywell.schemas.job_fit import ReadRequirements
from applywell.services.job_requirements import read_compared_requirements
from applywell.services.open_jobs import NoMarketsChosenError
from applywell.services.skill_demand import read_skill_demand

WEEKS_SHOWN: Final = 8
SKILLS_SHOWN: Final = 5
_WEEK: Final = timedelta(weeks=1)


async def read_insights(
    account_id: UUID, *, today: date, database: Database, settings: Settings
) -> Insights:
    async with database.consistent_reads() as session:
        ended = await list_ended_submissions(session, account_id)
        applied = [one for one in ended if one.state in ("sent", "by_hand")]
        compared = await read_compared_requirements(
            session,
            [one.posting_id for one in applied],
            await list_confirmed_facts(session, account_id),
            today,
        )
    return Insights(
        applied=len(applied),
        unconfirmed=sum(one.state == "unconfirmed" for one in ended),
        stops=Counter(one.stop.reason for one in ended if one.stop),
        weeks=_by_week(applied, today),
        platforms=Counter(one.platform for one in applied),
        markets=Counter(one.markets for one in applied),
        applied_by=Counter(map(_applied_by, applied)),
        shown_by_profile=Counter(_shown(compared.get(one.posting_id)) for one in applied),
        skills=await _most_wanted(account_id, today, database, settings) if applied else (),
    )


async def _most_wanted(
    account_id: UUID, today: date, database: Database, settings: Settings
) -> tuple[SkillCount, ...]:
    try:
        demand = await read_skill_demand(
            account_id, today=today, database=database, settings=settings
        )
    except NoMarketsChosenError:
        return ()
    most = sorted(demand.wanted, key=lambda one: len(one.jobs), reverse=True)
    return tuple(SkillCount(name=one.name, jobs=len(one.jobs)) for one in most[:SKILLS_SHOWN])


def _by_week(applied: Sequence[EndedSubmission], today: date) -> Mapping[date, int]:
    counted = Counter(_monday_of(one.ended_at.astimezone(UTC).date()) for one in applied)
    this_week = _monday_of(today)
    last_weeks = [this_week - ago * _WEEK for ago in reversed(range(WEEKS_SHOWN))]
    first = min(counted, default=this_week)
    return {monday: counted[monday] for monday in last_weeks if monday >= first}


def _monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _applied_by(submission: EndedSubmission) -> AppliedBy:
    if submission.state == "by_hand":
        return "by_hand"
    return "autopilot" if submission.by_agent else "approved"


def _shown(read: ReadRequirements | None) -> ShownByProfile:
    if read is None or read.partly_read:
        return "unknown"
    required = [
        one.answered for one in read.compared if one.answered.requirement.strength == "must"
    ]
    if not required:
        return "unknown"
    match sum(one.standing != "met" for one in required):
        case 0:
            return "everything"
        case 1:
            return "all_but_one"
        case _:
            return "less"
