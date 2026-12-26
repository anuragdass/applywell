"""What a checked resume offers as profile facts, for the person to confirm."""

from collections.abc import Callable, Hashable, Sequence
from functools import partial

from pydantic import TypeAdapter, ValidationError

from applywell.schemas.career import (
    CareerName,
    CareerShortName,
    Certification,
    Education,
    Highlight,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import (
    EVIDENCE_MAX_LENGTH,
    ConfirmedFact,
    FactValue,
    ProposableValue,
    ProposedFact,
    ResumeProposals,
)
from applywell.schemas.resume_facts import (
    CheckedResume,
    Doubt,
    DroppedFact,
    DropReason,
    EducationFact,
    EmploymentFact,
    FactPart,
    PartialDate,
    PositionFact,
)
from applywell.services.resume_facts.text_index import comparison_key
from applywell.services.resume_text.cleaning import comparable_link

_NAME: TypeAdapter[str] = TypeAdapter(CareerName)
_SHORT_NAME: TypeAdapter[str] = TypeAdapter(CareerShortName)
_HIGHLIGHT: TypeAdapter[str] = TypeAdapter(Highlight)


def resume_proposals(resume: CheckedResume) -> ResumeProposals:
    """In the resume's order. What does not fit the profile is left out and counted."""
    offered = _Offered()
    for employment in resume.experience:
        offered.employment(employment)
    for study in resume.education:
        offered.study(study)
    for skill in resume.skills:
        offered.add(
            FactPart.SKILL,
            partial(Skill, name=skill.value),
            skill.evidence.text,
            doubts=skill.doubts,
        )
    for course in resume.certifications:
        offered.add(
            FactPart.CERTIFICATION,
            partial(Certification, name=course.value),
            course.evidence.text,
        )
    for language in resume.languages:
        offered.add(
            FactPart.LANGUAGE, partial(Language, name=language.value), language.evidence.text
        )
    for link in resume.links:
        offered.add(
            FactPart.LINK, partial(Link, link_kind=link.kind, url=link.url), link.evidence.text
        )
    return ResumeProposals(facts=_once(offered.facts), dropped=offered.dropped)


def not_yet_confirmed(
    proposals: Sequence[ProposedFact], confirmed: Sequence[ConfirmedFact]
) -> tuple[ProposedFact, ...]:
    covered = {_repeat_key(fact.value) for fact in confirmed}
    return tuple(proposal for proposal in proposals if _repeat_key(proposal.value) not in covered)


def _repeat_key(value: FactValue) -> Hashable:
    """A name or an address however it is spelled; anything else only as a whole."""
    match value:
        case Skill() | Certification() | Language():
            return value.kind, comparison_key(value.name)
        case Link():
            # A path can tell two addresses apart by letter case alone.
            return value.kind, comparable_link(value.url)
        case _:
            return value


def _within_a_resume(proposal: ProposedFact) -> Hashable:
    # Two jobs or courses that read alike can still be two.
    match proposal.value:
        case Skill() | Certification() | Language() | Link():
            return _repeat_key(proposal.value)
        case _:
            return id(proposal)


def _once(proposals: Sequence[ProposedFact]) -> tuple[ProposedFact, ...]:
    """A name written twice is offered once, without a doubt if one writing raises none."""
    kept: dict[Hashable, ProposedFact] = {}
    for proposal in proposals:
        key = _within_a_resume(proposal)
        if key not in kept or (kept[key].doubts and not proposal.doubts):
            kept[key] = proposal
    return tuple(kept.values())


def _job_evidence(employment: EmploymentFact, position: PositionFact) -> str:
    """The position's quote, with the employer's line where that quote does not hold it."""
    own, named = position.evidence, employment.evidence
    if employment.employer is None or (own.start <= named.start and named.end <= own.end):
        return own.text
    room = max(0, EVIDENCE_MAX_LENGTH - len(named.text) - 1)
    quotes = ((named.start, named.text), (own.start, own.text[:room].rstrip()))
    return "\n".join(text for _, text in sorted(quotes) if text)


class _Offered:
    def __init__(self) -> None:
        self.facts: list[ProposedFact] = []
        self._dropped: list[DroppedFact] = []

    @property
    def dropped(self) -> tuple[DroppedFact, ...]:
        return tuple(self._dropped)

    def add(
        self,
        part: FactPart,
        value: Callable[[], ProposableValue],
        evidence: str,
        *,
        doubts: tuple[Doubt, ...] = (),
    ) -> None:
        try:
            proposed = ProposedFact(value=value(), evidence=evidence, doubts=doubts)
        except ValidationError:
            self._drop(part)
            return
        self.facts.append(proposed)

    def employment(self, employment: EmploymentFact) -> None:
        employer = self._fitting(FactPart.EMPLOYER, employment.employer, _NAME)
        doubts = (
            (Doubt.EMPLOYER_MAY_INCLUDE_PLACE,)
            if employer and employment.employer_may_include_place
            else ()
        )
        # An employer that no position stands under is still a job the person had.
        if not employment.positions and employer:
            self.add(
                FactPart.EMPLOYER,
                lambda: Job(employer=employer),
                employment.evidence.text,
                doubts=doubts,
            )
        for position in employment.positions:
            self._position(position, employer, _job_evidence(employment, position), doubts)

    def _position(
        self,
        position: PositionFact,
        employer: str | None,
        evidence: str,
        doubts: tuple[Doubt, ...],
    ) -> None:
        title = self._fitting(FactPart.TITLE, position.title, _NAME)
        location = self._fitting(FactPart.JOB_LOCATION, position.location, _SHORT_NAME)
        highlights = tuple(
            text
            for highlight in position.highlights
            if (text := self._fitting(FactPart.HIGHLIGHT, highlight.value, _HIGHLIGHT))
        )
        start, end, current = self._period(position.start, position.end, position.current)
        self.add(
            FactPart.POSITION,
            lambda: Job(
                employer=employer,
                title=title,
                location=location,
                start=start,
                end=end,
                current=current,
                highlights=highlights,
            ),
            evidence,
            doubts=(*position.doubts, *doubts),
        )

    def study(self, study: EducationFact) -> None:
        institution = self._fitting(FactPart.INSTITUTION, study.institution, _NAME)
        degree = self._fitting(FactPart.DEGREE, study.degree, _NAME)
        field = self._fitting(FactPart.FIELD, study.field, _NAME)
        result = self._fitting(FactPart.RESULT, study.result, _SHORT_NAME)
        start, end, _ = self._period(study.start, study.end, current=False)
        self.add(
            FactPart.EDUCATION,
            lambda: Education(
                institution=institution,
                degree=degree,
                field=field,
                start=start,
                end=end,
                result=result,
            ),
            study.evidence.text,
            doubts=study.doubts,
        )

    def _period(
        self, start: PartialDate | None, end: PartialDate | None, current: bool
    ) -> tuple[PartialDate | None, PartialDate | None, bool]:
        """Dates that cannot both be true are left out and counted, never the job or course."""
        if start and end and start.is_later_than(end):
            self._drop(FactPart.DATES, DropReason.DATES_OUT_OF_ORDER)
            return None, None, current
        if current and end:
            self._drop(FactPart.DATES)
            return start, None, False
        return start, end, current

    def _fitting(self, part: FactPart, text: str | None, kind: TypeAdapter[str]) -> str | None:
        if text is None:
            return None
        try:
            return kind.validate_python(text)
        except ValidationError:
            self._drop(part)
            return None

    def _drop(
        self, part: FactPart, reason: DropReason = DropReason.DOES_NOT_FIT_THE_PROFILE
    ) -> None:
        self._dropped.append(DroppedFact(part=part, reason=reason))
