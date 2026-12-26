"""Short ways to write a resume's text and the claims a model might make about it."""

from applywell.schemas.resume_answer import ResumeAnswer, ResumeItems
from applywell.schemas.resume_facts import CheckedResume, DropReason, FactPart, PartialDate
from applywell.services.resume_facts.checking import check_answer


def stated(value: str, line: int) -> dict[str, object]:
    return {"value": value, "line": line}


def names(lines: int | list[int], *values: str) -> dict[str, object]:
    numbers = [lines] if isinstance(lines, int) else lines
    # Skills are pointed to by their first and last line, other names by each line. `check` gives
    # the names of skills as the second answer.
    first, last = (numbers[0], numbers[-1]) if numbers else (0, 0)
    return {"lines": numbers, "first_line": first, "last_line": last, "names": list(values)}


def listed(*values: str, kind: str = "skill") -> list[dict[str, str]]:
    return [{"text": value, "kind": kind} for value in values]


def entry(first: int, last: int, employer_line: int = 0, **values: object) -> dict[str, object]:
    return {"first_line": first, "last_line": last, "employer_line": employer_line, **values}


def check(
    text: str, items: list[dict[str, str]] | None = None, /, **answer: object
) -> CheckedResume:
    first = ResumeAnswer.model_validate(answer)
    if items is None:
        items = [item for names in skill_names(answer) for item in listed(*names)]
    return check_answer(first, text, ResumeItems.model_validate({"items": items}))


def skill_names(answer: dict[str, object]) -> list[list[str]]:
    return names_in(answer, "skills")


def names_in(answer: dict[str, object], part: str) -> list[list[str]]:
    groups = answer.get(part)
    if not isinstance(groups, list):
        return []
    return [group["names"] for group in groups if isinstance(group, dict) and "names" in group]


def drops(result: CheckedResume) -> list[tuple[FactPart, DropReason]]:
    return [(fact.part, fact.reason) for fact in result.dropped]


def refusals(result: CheckedResume) -> list[tuple[FactPart, DropReason]]:
    """What was refused, without the count of what a list may still hold."""
    return [drop for drop in drops(result) if drop[1] is not DropReason.LIST_NOT_READ]


def month(date: PartialDate | None) -> str:
    if date is None:
        return ""
    return str(date.year) if date.month is None else f"{date.year}-{date.month}"
