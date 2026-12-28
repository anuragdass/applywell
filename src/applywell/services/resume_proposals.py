"""What a checked resume offers as profile facts, for the person to confirm."""

from collections.abc import Callable, Hashable, Sequence
from functools import partial

from pydantic import TypeAdapter, ValidationError

from applywell.schemas.career import (
    HIGHLIGHTS_MAX_CHARACTERS,
    HIGHLIGHTS_MAX_COUNT,
    Achievement,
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
from applywell.schemas.page_copy import UNREADABLE_WORD
from applywell.schemas.profile import (
    EVIDENCE_MAX_LENGTH,
    FactValue,
    ProposableValue,
    ProposedFact,
    ResumeProposals,
    SettledFact,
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
from applywell.services.fact_repeats import is_known_by_name, may_be_the_same, repeat_key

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
    for achievement in resume.achievements:
        offered.add(
            FactPart.ACHIEVEMENT,
            partial(Achievement, name=achievement.value),
            achievement.evidence.text,
            doubts=achievement.doubts,
        )
    for link in resume.links:
        offered.add(
            FactPart.LINK, partial(Link, link_kind=link.kind, url=link.url), link.evidence.text
        )
    return ResumeProposals(facts=_once(offered.facts), dropped=offered.dropped)


def not_yet_confirmed(
    proposals: Sequence[ProposedFact], settled: Sequence[SettledFact]
) -> tuple[ProposedFact, ...]:
    """What repeats a settled fact is left out, and what may repeat one comes with a doubt."""
    known = [value for fact in settled for value in (fact.value, *fact.former_values)]
    covered = {repeat_key(value) for value in known}
    return tuple(
        _doubted_if_alike(proposal, known)
        for proposal in proposals
        if repeat_key(proposal.value) not in covered
    )


def _doubted_if_alike(proposal: ProposedFact, known: Sequence[FactValue]) -> ProposedFact:
    if not any(may_be_the_same(proposal.value, value) for value in known):
        return proposal
    doubt = (
        Doubt.LIKE_A_CONFIRMED_JOB
        if isinstance(proposal.value, Job)
        else Doubt.LIKE_A_CONFIRMED_COURSE
    )
    return proposal.model_copy(update={"doubts": (*proposal.doubts, doubt)})


def _within_a_resume(proposal: ProposedFact) -> Hashable:
    # Two jobs or courses that read alike can still be two.
    return repeat_key(proposal.value) if is_known_by_name(proposal.value) else id(proposal)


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
            offered = value()
            if UNREADABLE_WORD in offered.model_dump_json():
                doubts = (*doubts, Doubt.UNREADABLE_WORD)
            proposed = ProposedFact(value=offered, evidence=evidence, doubts=doubts)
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
        highlights = self._points([highlight.value for highlight in position.highlights])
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

    def _points(self, written: Sequence[str]) -> tuple[str, ...]:
        """As many as one job holds. Each one left out is counted."""
        kept: list[str] = []
        room = HIGHLIGHTS_MAX_CHARACTERS
        for value in written:
            text = self._fitting(FactPart.HIGHLIGHT, value, _HIGHLIGHT)
            if text is None:
                continue
            if len(kept) == HIGHLIGHTS_MAX_COUNT or len(text) > room:
                self._drop(FactPart.HIGHLIGHT)
                continue
            kept.append(text)
            room -= len(text)
        return tuple(kept)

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
