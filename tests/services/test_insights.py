from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, insert

from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord, SubmissionRecord
from applywell.schemas.insights import Insights, SkillCount
from applywell.schemas.jobs import Platform
from applywell.schemas.profile import Market
from applywell.schemas.submission_states import SubmissionState
from applywell.services.insights import read_insights
from tests.conftest import add_account
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.test_open_jobs import Job, add_job
from tests.services.test_skill_demand import DOCKER, KUBERNETES, ask_in_jobs, board_id, seeker

__all__ = ["board_id", "seeker"]

TODAY = date(2026, 3, 18)
THIS_WEEK = date(2026, 3, 16)
NOON = datetime(2026, 3, 18, 12, tzinfo=UTC)
NOTHING = Insights(
    applied=0,
    unconfirmed=0,
    stops={},
    weeks={THIS_WEEK: 0},
    platforms={},
    markets={},
    applied_by={},
    shown_by_profile={},
)


@dataclass(frozen=True, kw_only=True)
class Ended:
    state: SubmissionState = "sent"
    ended_at: datetime = NOON
    by_agent: bool = False
    platform: Platform = "greenhouse"
    markets: tuple[Market, ...] = ("us",)
    asks: tuple[Asks, ...] = ()


async def end(database: Database, account_id: UUID, ended: Ended = Ended()) -> None:
    """An application that has come to its end."""
    async with database.unit_of_work() as session:
        region = "global" if ended.platform == "lever" else None
        board = JobBoardRecord(platform=ended.platform, name=str(uuid4()), region=region)
        session.add(board)
        await session.flush()
        of_board = board.id
    job = Job(markets=ended.markets, closed=True)
    posting_id = await add_job(database, of_board, f"Gardener {uuid4()}", job)
    if ended.asks:
        await was_read(database, posting_id, *ended.asks)
    async with database.unit_of_work() as session:
        await session.execute(
            insert(SubmissionRecord).values(
                account_id=account_id,
                posting_id=posting_id,
                state=ended.state,
                by_agent=ended.by_agent,
                next_step_at=func.now() if ended.state == "approved" else None,
                stop={"reason": "captcha", "problems": []} if ended.state == "stopped" else None,
                begun_at=ended.ended_at,
                ended_at=ended.ended_at,
                sent={},
            )
        )


async def insights(database: Database, settings: Settings, account_id: UUID) -> Insights:
    return await read_insights(account_id, today=TODAY, database=database, settings=settings)


async def test_only_what_the_employer_got_counts_as_applied(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    states: tuple[SubmissionState, ...] = (
        "sent",
        "by_hand",
        "unconfirmed",
        "stopped",
        "stopped",
        "approved",
        "sending",
    )
    for state in states:
        await end(database, account_id, Ended(state=state))

    found = await insights(database, settings, account_id)

    assert (found.applied, found.unconfirmed, found.stops) == (2, 1, {"captcha": 2})
    assert found.applied_by == {"approved": 1, "by_hand": 1}


async def test_applications_are_counted_by_how_and_where_they_went(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    await end(database, account_id, Ended(by_agent=True))
    await end(database, account_id, Ended(platform="lever", markets=("us", "india")))
    await end(database, account_id, Ended(platform="lever", markets=()))

    found = await insights(database, settings, account_id)

    assert found.applied_by == {"autopilot": 1, "approved": 2}
    assert found.platforms == {"greenhouse": 1, "lever": 2}
    assert found.markets == {
        frozenset({"us"}): 1,
        frozenset({"us", "india"}): 1,
        frozenset(): 1,
    }


async def test_the_weeks_run_from_the_first_application_without_a_gap(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    sunday_night = datetime(2026, 3, 1, 23, 59, tzinfo=UTC)
    for moment in (NOON, NOON, sunday_night):
        await end(database, account_id, Ended(ended_at=moment))

    assert (await insights(database, settings, account_id)).weeks == {
        date(2026, 2, 23): 1,
        date(2026, 3, 2): 0,
        date(2026, 3, 9): 0,
        THIS_WEEK: 2,
    }


async def test_older_weeks_are_left_out_of_the_weeks_only(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    await end(database, account_id, Ended(ended_at=NOON - timedelta(weeks=8)))
    await end(database, account_id, Ended(ended_at=NOON - timedelta(weeks=7)))

    found = await insights(database, settings, account_id)

    assert found.applied == 2
    assert (len(found.weeks), sum(found.weeks.values())) == (8, 1)


async def test_the_jobs_are_set_against_the_profile_as_it_is_now(
    database: Database, settings: Settings, seeker: UUID
) -> None:
    degree = Asks("education", ("Bachelor's degree",))
    wished = Asks("skill", ("Terraform",), strength="nice")
    for asks in ((degree, wished), (degree, DOCKER), (DOCKER, KUBERNETES), (wished,), ()):
        await end(database, seeker, Ended(asks=asks))

    found = await insights(database, settings, seeker)

    assert found.shown_by_profile == {
        "everything": 1,
        "all_but_one": 1,
        "less": 1,
        "unknown": 2,
    }


async def test_the_skills_come_from_the_open_jobs_that_fit(
    database: Database, settings: Settings, seeker: UUID, board_id: UUID
) -> None:
    await ask_in_jobs(database, board_id, (KUBERNETES,), (KUBERNETES, DOCKER), (KUBERNETES, DOCKER))
    assert (await insights(database, settings, seeker)).skills == ()

    await end(database, seeker)

    assert (await insights(database, settings, seeker)).skills == (
        SkillCount(name="Kubernetes", jobs=3),
        SkillCount(name="Docker", jobs=2),
    )


@pytest.mark.usefixtures("board_id")
async def test_nothing_of_another_account_is_counted(
    database: Database, settings: Settings, account_id: UUID
) -> None:
    await end(database, await add_account(database, "other@example.com"))

    assert await insights(database, settings, account_id) == NOTHING
