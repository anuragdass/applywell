from dataclasses import dataclass
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import func, select, update

from applywell.clients.chat_model import QuotaUsedUpError
from applywell.config import Settings
from applywell.db.connection import Database
from applywell.db.fitted_resumes import keep_made_resume
from applywell.db.models import ApplicationRecord, FittedResumeRecord
from applywell.db.submissions import load_submission
from applywell.graphs.application import PreparationContext, prepare_application
from applywell.schemas.applications import WantedJob
from applywell.schemas.career import Job, Skill
from applywell.schemas.fitted_resumes import FittedResume
from applywell.schemas.llm import Provider
from applywell.schemas.profile import FactValue, FullName, WorkEligibility
from applywell.schemas.resume_document import EntrySection
from applywell.schemas.tailoring import Tailoring
from applywell.services.applications import (
    ApplicationNotFoundError,
    ApplicationView,
    read_application,
)
from applywell.services.preparation_waits import put_back_after
from applywell.services.resume_choice import (
    FittedView,
    ask_for_fitted_resume,
    read_fitted_resume,
    resume_version,
    use_fitted_resume,
    use_uploaded_resume,
)
from tests.conftest import add_account
from tests.db.test_autopilot import approvals, is_held_back, switch_on
from tests.db.test_resumes import keep
from tests.db.test_submissions import approve_as_shown, begin, claim
from tests.graphs.test_application import (
    EMAIL,
    TODAY,
    ai,
    ask_in_form,
    board_id,
    due,
    end_wait,
    job,
    prepare,
    seconds_to_wait,
    state,
    stored,
)
from tests.graphs.test_application import claim as claim_preparation
from tests.services.application_answers.asking import asked
from tests.services.requirement_fit.asking import Asks, was_read
from tests.services.resume_facts.fake_model import UseModel
from tests.services.test_tailoring import drafted, reviewed

__all__ = ["ai", "board_id", "job"]

RESUME = asked("Resume/CV", "file", field="resume")
SMALL = "Was helping to plant 40 apple trees"
LARGE = "Wrote the weekly plan for watering"
BETTER_SMALL = "Helped to plant 40 apple trees"
BETTER_LARGE = "Wrote weekly plans for watering"
WORK = Job(title="Gardener", employer="Example Park", current=True, highlights=(LARGE, SMALL))
NAME = FullName(name="Asha Testperson")
# As the model sees them: 1 the plan, 2 the trees.
REWORDED = drafted((1, BETTER_LARGE), (2, BETTER_SMALL), points=(2,))
BOTH_TRUE = reviewed(True, True)


@dataclass(frozen=True)
class Fitting:
    database: Database
    settings: Settings
    job: WantedJob
    use_model: UseModel

    async def ask(self) -> bool:
        return await ask_for_fitted_resume(self.job, database=self.database)

    async def make(self, *replies: AIMessage, with_model: bool = True) -> None:
        self.use_model(*replies)
        await prepare(self.database, self.settings, self.job, with_model=with_model)

    async def view(self) -> ApplicationView:
        return await read_application(
            self.job.account_id, self.job.posting_id, database=self.database
        )

    async def fitted(self) -> FittedResume | None:
        return (await self.view()).fitted

    async def shown(self) -> FittedView:
        return await read_fitted_resume(self.job, "person@example.com", database=self.database)

    async def points(self) -> tuple[str, ...]:
        document = (await self.shown()).document
        assert document is not None
        [work] = [one for one in document.sections if isinstance(one, EntrySection)]
        return work.entries[0].points

    async def use(self, *reworded: int, seen: str | None = None) -> bool:
        return await use_fitted_resume(
            self.job,
            seen=seen or resume_version(await self.view()),
            reworded=reworded,
            database=self.database,
        )

    async def use_uploaded(self) -> bool:
        return await use_uploaded_resume(self.job, database=self.database)

    async def goes(self) -> Tailoring | None:
        """What an approved application would take along."""
        assert await approve_as_shown(self.database, self.job)
        claimed = await claim(self.database, self.job)
        async with self.database.unit_of_work() as session:
            basis = await load_submission(session, claimed)
        assert basis is not None
        return basis.tailoring


@pytest.fixture
async def fitting(database: Database, ai: Settings, use_model: UseModel, job: WantedJob) -> Fitting:
    """An application that is ready, with a resume, for a job whose text has been read."""
    use_model()
    await keep(database, job.account_id)
    await ask_in_form(database, job.posting_id, EMAIL, RESUME)
    await was_read(database, job.posting_id, Asks("skill", ("Orchards",)))
    for value in (NAME, WORK):
        await state(value, database, job)
    await prepare(database, ai, job)
    return Fitting(database, ai, job, use_model)


@pytest.fixture
async def to_check(fitting: Fitting) -> Fitting:
    assert await fitting.ask()
    await fitting.make(REWORDED, BOTH_TRUE)
    return fitting


async def test_a_resume_is_fitted_only_when_the_person_asks_and_waits_for_their_look(
    fitting: Fitting,
) -> None:
    assert (await fitting.view()).can_fit_the_resume
    assert await fitting.fitted() is None

    assert await fitting.ask()
    assert await fitting.fitted() == FittedResume(state="asked")
    assert await due(fitting.database) == [fitting.job]
    await fitting.make(REWORDED, BOTH_TRUE)

    fitted = await fitting.fitted()
    assert fitted is not None
    assert fitted.state == "to_check"
    assert (await stored(fitting.database)).state == "ready"
    assert await fitting.points() == (BETTER_SMALL, BETTER_LARGE)
    assert await fitting.goes() is None


async def test_the_person_keeps_their_own_words_where_they_like_them_better(
    to_check: Fitting,
) -> None:
    assert await to_check.use(0)

    assert await to_check.points() == (SMALL, BETTER_LARGE)
    tailoring = await to_check.goes()
    assert tailoring is not None
    assert [one.wanted for one in tailoring.rewordings] == [True, False]


async def test_a_choice_can_be_changed_and_has_to_be_approved_again(to_check: Fitting) -> None:
    assert await to_check.use(0, 1)
    assert await approve_as_shown(to_check.database, to_check.job)

    assert await to_check.use()

    assert await approvals(to_check.database) == []
    assert await to_check.points() == (SMALL, LARGE)


async def test_what_the_person_did_not_see_is_not_used(to_check: Fitting) -> None:
    seen = (await to_check.view()).version
    await to_check.use(0)

    assert not await to_check.use(0, 1, seen=seen)
    assert await to_check.points() == (SMALL, BETTER_LARGE)


async def test_going_back_to_the_uploaded_resume_withdraws_what_was_approved_with_the_other(
    to_check: Fitting,
) -> None:
    await to_check.use(0, 1)
    assert await approve_as_shown(to_check.database, to_check.job)

    assert await to_check.use_uploaded()

    assert await approvals(to_check.database) == []
    assert await to_check.fitted() is None
    assert await to_check.goes() is None


async def test_an_approval_with_the_uploaded_resume_outlives_the_fitted_one(
    to_check: Fitting,
) -> None:
    assert await approve_as_shown(to_check.database, to_check.job)

    assert await to_check.use_uploaded()

    assert await approvals(to_check.database) == [False]
    assert await to_check.fitted() is None


async def test_the_person_need_not_wait_for_a_resume_they_asked_for(fitting: Fitting) -> None:
    await fitting.ask()

    assert await fitting.use_uploaded()
    await fitting.make()

    assert (await stored(fitting.database)).state == "ready"
    assert await fitting.fitted() is None


async def test_a_change_of_the_profile_makes_it_again_and_the_old_one_is_not_shown(
    to_check: Fitting,
) -> None:
    await to_check.use(0, 1)
    await state(Skill(name="Pruning"), to_check.database, to_check.job)
    assert (await to_check.shown()).document is None

    await to_check.make(REWORDED, BOTH_TRUE)

    fitted = await to_check.fitted()
    assert fitted is not None
    assert fitted.state == "to_check"
    assert await is_held_back(to_check.database)
    assert await to_check.goes() is None


async def test_a_change_that_no_resume_shows_keeps_the_choice(to_check: Fitting) -> None:
    await to_check.use(0, 1)
    permission = WorkEligibility(
        kind="work_eligibility_us", authorized=True, needs_sponsorship=False
    )
    await state(permission, to_check.database, to_check.job)

    await to_check.make()

    fitted = await to_check.fitted()
    assert fitted is not None
    assert fitted.state == "in_use"


@pytest.mark.parametrize(
    ("change", "replies", "with_model", "outcome"),
    [
        (None, (drafted(),), True, "nothing_to_change"),
        (Skill(name="日本語"), (), True, "not_writable"),
        (None, (), False, "not_made"),
    ],
)
async def test_without_a_fitted_resume_the_uploaded_one_goes(
    fitting: Fitting,
    change: FactValue | None,
    replies: tuple[AIMessage, ...],
    with_model: bool,
    outcome: str,
) -> None:
    if change:
        await state(change, fitting.database, fitting.job)
        await fitting.make()
    await fitting.ask()

    await fitting.make(*replies, with_model=with_model)

    fitted = await fitting.fitted()
    assert fitted is not None
    assert (fitted.state, fitted.tailoring) == (outcome, None)
    assert not await fitting.use()
    assert await fitting.goes() is None


async def test_a_resume_that_could_not_be_made_can_be_asked_for_again(fitting: Fitting) -> None:
    await fitting.ask()
    await fitting.make(with_model=False)

    assert await fitting.ask()
    await fitting.make(REWORDED, BOTH_TRUE)

    assert await fitting.points() == (BETTER_SMALL, BETTER_LARGE)


async def test_an_ai_without_quota_makes_it_later(fitting: Fitting) -> None:
    await fitting.ask()
    fitting.use_model().failure = QuotaUsedUpError(Provider.GROQ, "RateLimitError", 429, None)
    claimed = await claim_preparation(fitting.database, fitting.job)
    context = PreparationContext(fitting.database, fitting.settings, TODAY, True)

    with pytest.raises(QuotaUsedUpError) as refused:
        await prepare_application(claimed, context)
    await put_back_after(
        refused.value, claimed, database=fitting.database, settings=fitting.settings
    )

    assert await seconds_to_wait(fitting.database) == pytest.approx(900, abs=5)
    await end_wait(fitting.database)
    await fitting.make(REWORDED, BOTH_TRUE)
    assert await fitting.points() == (BETTER_SMALL, BETTER_LARGE)


async def test_it_is_not_offered_for_a_job_whose_text_was_not_read(
    database: Database, ai: Settings, use_model: UseModel, job: WantedJob
) -> None:
    use_model()
    await keep(database, job.account_id)
    await ask_in_form(database, job.posting_id, EMAIL, RESUME)
    await prepare(database, ai, job)
    unread = Fitting(database, ai, job, use_model)

    assert not (await unread.view()).can_fit_the_resume
    assert not await unread.ask()


async def test_it_is_not_offered_where_no_resume_is_asked_for(fitting: Fitting) -> None:
    await ask_in_form(fitting.database, fitting.job.posting_id, EMAIL)
    await end_wait_of_ready(fitting.database)
    await fitting.make()

    assert not (await fitting.view()).can_fit_the_resume
    assert not await fitting.ask()


async def end_wait_of_ready(database: Database) -> None:
    async with database.unit_of_work() as session:
        await session.execute(
            update(ApplicationRecord).values(state="preparing", next_step_at=func.now())
        )


async def test_nothing_changes_once_the_application_is_being_sent(to_check: Fitting) -> None:
    await to_check.use(0, 1)
    assert await approve_as_shown(to_check.database, to_check.job)
    await begin(to_check.database, await claim(to_check.database, to_check.job))

    assert not await to_check.ask()
    assert not await to_check.use()
    assert not await to_check.use_uploaded()

    async with to_check.database.unit_of_work() as session:
        assert (await session.scalars(select(FittedResumeRecord.state))).one() == "in_use"


async def test_nobody_reaches_the_resume_of_another_account(to_check: Fitting) -> None:
    stranger = await add_account(to_check.database, "other@example.com")
    theirs = to_check.job.model_copy(update={"account_id": stranger})

    for attempt in (
        read_fitted_resume(theirs, "other@example.com", database=to_check.database),
        ask_for_fitted_resume(theirs, database=to_check.database),
        use_fitted_resume(theirs, seen="", reworded=(), database=to_check.database),
        use_uploaded_resume(theirs, database=to_check.database),
    ):
        with pytest.raises(ApplicationNotFoundError):
            await attempt


async def test_autopilot_does_not_send_before_the_person_has_looked(fitting: Fitting) -> None:
    await switch_on(fitting.database, fitting.job.account_id)
    await fitting.ask()

    await fitting.make(REWORDED, BOTH_TRUE)

    assert await approvals(fitting.database) == []


async def test_a_late_preparation_writes_no_resume(fitting: Fitting) -> None:
    await fitting.ask()
    late = await claim_preparation(fitting.database, fitting.job)
    await fitting.use_uploaded()

    async with fitting.database.unit_of_work() as session:
        made = FittedResume(state="to_check", made_from=str(uuid4()), tailoring=Tailoring())
        assert not await keep_made_resume(session, late, made)

    assert await fitting.fitted() is None
