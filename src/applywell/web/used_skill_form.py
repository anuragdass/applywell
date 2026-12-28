"""The form in which a person says that they have a skill, and where they used it."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError

from applywell.schemas.career import HIGHLIGHT_MAX_LENGTH, Highlight, Job, Skill, SkillForm
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.profile_text import UNSTORABLE_TEXT
from applywell.services.used_skills import SkillUse
from applywell.web.career_form import (
    UNSAVEABLE_CHARACTER,
    UNUSABLE,
    check_career_form,
)
from applywell.web.hidden_characters import clean_text
from applywell.web.refused_form import TOO_LONG_TYPES, RefusedForm

SAY_WHAT_YOU_DID: Final = "Say in a sentence what you did with it there, or choose no job."
CHOOSE_THE_JOB: Final = "Choose the job this was in, or clear what you wrote below."
JOB_IS_GONE: Final = "That job is no longer in your profile. Choose another one."
JOB_IS_FULL: Final = "No more fits into what your profile says about that job. Shorten it there."
_TOO_LONG: Final = f"Use {HIGHLIGHT_MAX_LENGTH:,} characters at most."
_DID: Final[TypeAdapter[str]] = TypeAdapter(Highlight)


class UsedSkillForm(BaseModel):
    name: str = ""
    job: str = ""
    did: str = ""


@dataclass(frozen=True)
class UsedSkill:
    skill: Skill
    use: SkillUse | None


@dataclass(frozen=True)
class UsedSkillFields:
    form: UsedSkillForm = field(repr=False)
    jobs: Mapping[str, str] = field(repr=False)
    errors: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def jobs_to_choose(confirmed: Sequence[ConfirmedFact]) -> dict[str, str]:
    return {str(fact.id): _spoken(fact.value) for fact in confirmed if isinstance(fact.value, Job)}


def _spoken(job: Job) -> str:
    named = [name for name in (job.title, job.employer) if name and clean_text(name)]
    return clean_text(" at ".join(named)) or "A job without a name"


def read_used_skill(form: UsedSkillForm, jobs: Mapping[str, str]) -> UsedSkill | UsedSkillFields:
    """The fields with what is wrong in them, when something is."""
    errors: dict[str, tuple[str, ...]] = {}
    skill = check_career_form(SkillForm(name=form.name))
    if isinstance(skill, RefusedForm):
        errors |= skill.errors
    did = _read_did(form.did, errors)
    if form.job and form.job not in jobs:
        errors["job"] = (JOB_IS_GONE,)
    elif form.did.strip() and not form.job:
        errors["job"] = (CHOOSE_THE_JOB,)
    elif form.job and not form.did.strip():
        errors["did"] = (SAY_WHAT_YOU_DID,)
    if errors or not isinstance(skill, Skill):
        return UsedSkillFields(form, jobs, errors)
    return UsedSkill(skill, SkillUse(UUID(form.job), did) if did else None)


def _read_did(typed: str, errors: dict[str, tuple[str, ...]]) -> str | None:
    if not typed.strip():
        return None
    try:
        return _DID.validate_python(typed)
    except ValidationError as refused:
        kind = refused.errors()[0]["type"]
        messages = dict.fromkeys(TOO_LONG_TYPES, _TOO_LONG) | {
            UNSTORABLE_TEXT: UNSAVEABLE_CHARACTER
        }
        errors["did"] = (messages.get(kind, UNUSABLE),)
        return None
