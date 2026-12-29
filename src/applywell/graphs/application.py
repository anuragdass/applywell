"""Prepares one application: code answers what the profile settles, and the rest waits for the
person, with what the model suggests.
A resume fitted to the job is made only when the person asked for it.

It keeps no checkpoints: the wait for the person is the row of the application, and a run that was
stopped starts again.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from applywell.config import Settings
from applywell.db.applications import finish_preparation, load_basis, record_news
from applywell.db.autopilot import approve_for_the_person
from applywell.db.connection import Database
from applywell.db.fitted_resumes import keep_made_resume
from applywell.db.submissions import leave_to_the_person
from applywell.schemas.application_answers import QuestionOutcome
from applywell.schemas.applications import ApplicationBasis, ApplicationClaim, WantedJob
from applywell.schemas.fitted_resumes import FittedResume
from applywell.services.alert_planning import plan_alert
from applywell.services.application_answers import (
    Applicant,
    JobAsked,
    answer_by_code,
    keep_settled,
    leave_the_rest,
    needs_a_look,
    questions_for_the_model,
    recall_given,
    settled_questions,
    state_of,
    still_counts,
)
from applywell.services.application_answers.by_model import suggest_answers
from applywell.services.resume_fitting import has_to_be_made, make_fitted_resume


@dataclass(frozen=True, slots=True)
class PreparationContext:
    database: Database
    settings: Settings = field(repr=False)
    today: date
    may_ask_the_model: bool


class _Claimed(TypedDict):
    claim: ApplicationClaim


class _Loaded(_Claimed):
    basis: ApplicationBasis | None


class _WithBasis(_Claimed):
    basis: ApplicationBasis


class _Settled(_WithBasis):
    outcomes: tuple[QuestionOutcome, ...]


class _Finished(_Settled):
    fitted: NotRequired[FittedResume]


class _FoundBasis(TypedDict):
    basis: ApplicationBasis | None


class _FoundOutcomes(TypedDict):
    outcomes: tuple[QuestionOutcome, ...]


class _FoundResume(TypedDict):
    fitted: FittedResume


class _State(_Loaded):
    outcomes: tuple[QuestionOutcome, ...]
    fitted: NotRequired[FittedResume]


async def _load(state: _Claimed, runtime: Runtime[PreparationContext]) -> _FoundBasis:
    async with runtime.context.database.consistent_reads() as session:
        return {"basis": await load_basis(session, state["claim"])}


def _unless_withdrawn(state: _Loaded) -> Literal["settle_by_code", "__end__"]:
    return "__end__" if state["basis"] is None else "settle_by_code"


def _settle_by_code(state: _WithBasis, runtime: Runtime[PreparationContext]) -> _FoundOutcomes:
    basis, today = state["basis"], runtime.context.today
    job = JobAsked.at(basis.company, basis.locations)
    applicant = Applicant(basis.email, basis.resume_format, basis.facts)
    outcomes = answer_by_code(basis.form, applicant, job)
    kept = keep_settled(outcomes, basis, today=today)
    given = [one for one in basis.given if still_counts(one, basis.facts, today=today)]
    return {"outcomes": recall_given(basis.form, kept, given, job)}


def _if_the_model_can_help(
    state: _Settled,
) -> Literal["suggest", "fit_resume", "keep"]:
    # A form that cannot be filled in is not worth asking the model about.
    open_to_it = state_of(state["basis"].form, state["outcomes"]) == "preparing"
    return "suggest" if open_to_it else _if_a_resume_is_wanted(state)


def _if_a_resume_is_wanted(state: _Settled) -> Literal["fit_resume", "keep"]:
    return "fit_resume" if has_to_be_made(state["basis"]) else "keep"


async def _suggest(state: _Settled, runtime: Runtime[PreparationContext]) -> _FoundOutcomes:
    context, basis, outcomes = runtime.context, state["basis"], state["outcomes"]
    suggested = (
        await suggest_answers(
            questions_for_the_model(basis.form, outcomes),
            basis.facts,
            today=context.today,
            settings=context.settings,
        )
        if context.may_ask_the_model
        else {}
    )
    return {"outcomes": leave_the_rest(basis.form, outcomes, suggested)}


async def _fit_resume(state: _Settled, runtime: Runtime[PreparationContext]) -> _FoundResume:
    context = runtime.context
    fitted = await make_fitted_resume(
        state["basis"], may_ask_the_model=context.may_ask_the_model, settings=context.settings
    )
    return {"fitted": fitted}


async def _keep(state: _Finished, runtime: Runtime[PreparationContext]) -> None:
    basis, outcomes, claim = state["basis"], state["outcomes"], state["claim"]
    fitted = state.get("fitted")
    async with runtime.context.database.unit_of_work() as session:
        made = fitted is not None and await keep_made_resume(session, claim, fitted)
        state_now = state_of(basis.form, outcomes)
        is_news = await finish_preparation(
            session,
            claim,
            basis.basis_key,
            settled_questions(outcomes, basis),
            state_now,
        )
        if is_news is None:
            return
        job = WantedJob(account_id=claim.account_id, posting_id=claim.posting_id)
        is_left = needs_a_look(outcomes, basis) and await leave_to_the_person(session, job)
        tells = is_news or made or (is_left and state_now == "ready")
        settings = runtime.context.settings
        outcome = (
            await approve_for_the_person(session, job, settings.company_limit)
            if state_now == "ready"
            else None
        )
        if outcome == "left_to_the_person" or (outcome in (None, "still_waits") and tells):
            await plan_alert(session, claim.account_id, settings)
            await record_news(session, claim.account_id, [claim.posting_id])


PREPARATION: Final = (
    StateGraph(_State, context_schema=PreparationContext, input_schema=_Claimed)
    .add_node("load", _load)
    .add_node("settle_by_code", _settle_by_code)
    .add_node("suggest", _suggest)
    .add_node("fit_resume", _fit_resume)
    .add_node("keep", _keep)
    .add_edge(START, "load")
    .add_conditional_edges("load", _unless_withdrawn)
    .add_conditional_edges("settle_by_code", _if_the_model_can_help)
    .add_conditional_edges("suggest", _if_a_resume_is_wanted)
    .add_edge("fit_resume", "keep")
    .add_edge("keep", END)
    .compile()
)


async def prepare_application(claim: ApplicationClaim, context: PreparationContext) -> None:
    await PREPARATION.ainvoke({"claim": claim}, context=context)
