from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property

from applywell.schemas.profile import SINGLE_VALUE_KINDS, ConfirmedFact
from applywell.schemas.resumes import ResumeFormat


@dataclass(frozen=True)
class Applicant:
    """What may be used to answer for a person: only what they confirmed."""

    email: str = field(repr=False)
    resume_format: ResumeFormat | None
    facts: tuple[ConfirmedFact, ...] = field(repr=False)

    @cached_property
    def single_facts(self) -> Mapping[str, ConfirmedFact]:
        return {
            fact.value.kind: fact for fact in self.facts if fact.value.kind in SINGLE_VALUE_KINDS
        }

    def single(self, kind: str) -> ConfirmedFact | None:
        return self.single_facts.get(kind)
