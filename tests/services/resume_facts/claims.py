"""Short ways to write a resume's text and the claims a model might make about it."""

from applywell.schemas.resume_answer import ResumeAnswer
from applywell.schemas.resume_facts import CheckedResume, DropReason, FactPart, PartialDate
from applywell.services.resume_facts.checking import check_answer


def stated(value: str, line: int) -> dict[str, object]:
    return {"value": value, "line": line}


def names(lines: int | list[int], *values: str) -> dict[str, object]:
    return {"lines": [lines] if isinstance(lines, int) else lines, "names": list(values)}


def entry(first: int, last: int, employer_line: int = 0, **values: object) -> dict[str, object]:
    return {"first_line": first, "last_line": last, "employer_line": employer_line, **values}


def check(text: str, **answer: object) -> CheckedResume:
    return check_answer(ResumeAnswer.model_validate(answer), text)


def drops(result: CheckedResume) -> list[tuple[FactPart, DropReason]]:
    return [(fact.part, fact.reason) for fact in result.dropped]


def month(date: PartialDate | None) -> str:
    if date is None:
        return ""
    return str(date.year) if date.month is None else f"{date.year}-{date.month}"
