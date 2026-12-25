"""Keeps of each course of study what its own lines show."""

from applywell.schemas.resume_answer import Education
from applywell.schemas.resume_facts import Doubt, DropReason, EducationFact, FactPart
from applywell.services.resume_facts.entries import Entries
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.wording import is_school_board, without_score_label


def check_education(
    proof: Proof, entries: Entries, claims: list[Education]
) -> tuple[EducationFact, ...]:
    facts = (_study(proof, entries, claim) for claim in claims)
    return unique(filter(None, facts), lambda fact: fact.model_dump_json(exclude={"evidence"}))


def _study(proof: Proof, entries: Entries, claim: Education) -> EducationFact | None:
    if not (entry := proof.lines.span(claim.first_line, claim.last_line)):
        proof.drop(FactPart.EDUCATION, DropReason.WRONG_PLACE)
        return None
    institution = proof.value(FactPart.INSTITUTION, claim.institution, entry)
    degree = proof.value(FactPart.DEGREE, claim.degree, entry)
    field = proof.value(FactPart.FIELD, claim.field, entry)
    if field and is_school_board(field):
        proof.drop(FactPart.FIELD, DropReason.WRONG_KIND)
        field = None
    if not (institution or degree or field):
        proof.drop(FactPart.EDUCATION, DropReason.NOTHING_TO_NAME_IT)
        return None
    result = proof.value(FactPart.RESULT, claim.result, entry)
    dates, _ = entries.read_dates(claim.dates, (entry,), lone_date_is_an_end=True)
    numbers = range(claim.first_line, claim.last_line + 1)
    doubts = entries.date_doubts(numbers, (), dates)
    written = (institution, degree, field, result)
    if any(value and not proof.index.find_words(value, entry) for value in written):
        doubts.append(Doubt.VALUE_ACROSS_LINES)
    if entries.lines_are_shared(claim):
        doubts.append(Doubt.LINES_SHARED)
    return EducationFact(
        institution=institution,
        degree=degree,
        field=field,
        start=dates.start,
        end=dates.end,
        result=None if result is None else without_score_label(result),
        evidence=proof.evidence(entry),
        doubts=tuple(doubts),
    )
