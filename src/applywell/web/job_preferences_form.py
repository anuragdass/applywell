import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from applywell.schemas.jobs import Workplace
from applywell.schemas.profile import (
    CITIES_MAX_COUNT,
    COMPANIES_TO_AVOID_MAX_COUNT,
    ROLES_MAX_COUNT,
    JobPreferences,
    JobPreferencesForm,
    Level,
)
from applywell.schemas.profile_text import SHORT_NAME_MAX_LENGTH, UNCLEANED_FACTOR
from applywell.web.job_cards import clean_text
from applywell.web.refused_form import TOO_LONG_TYPES, RefusedForm

LEVEL_NAMES: Final[dict[Level, str]] = {
    "intern": "Internship",
    "entry": "Entry level",
    "mid": "Mid level",
    "senior": "Senior",
    "lead": "Lead",
    "manager": "Manager",
    "director": "Director",
    "executive": "Executive",
}
WORKPLACE_NAMES: Final[dict[Workplace, str]] = {
    "remote": "Remote",
    "hybrid": "Hybrid",
    "onsite": "On site",
}

NO_ROLE = "Enter at least one role, such as “Backend engineer”."
CHOOSE_LEVELS = "Choose levels from the list."
CHOOSE_WORKPLACE = "Choose at least one: remote, hybrid or on site."
SAY_WHETHER_TO_MOVE = "Say whether you would move to another city for a job."

LINES_NAMED = 3
QUOTE_MAX_LENGTH = 40
# Unicode isolates, so that right-to-left text in a quote cannot reorder the sentence around it.
_ISOLATE, _END_ISOLATE = "\u2068", "\u2069"
_LINE_END = re.compile(r"\r\n|\r|\n")
_YES_NO: Final = {"yes": True, "no": False}


@dataclass(frozen=True)
class _ListField:
    plural: str
    subject: str
    max_count: int

    @property
    def lines_read(self) -> int:
        # The contract refuses a longer list before cleaning it, so more need not be read.
        return self.max_count * UNCLEANED_FACTOR


@dataclass(frozen=True)
class _Line:
    number: int
    text: str = field(repr=False)


@dataclass(frozen=True)
class _Problem:
    of_one: str
    of_many: str


_TOO_LONG: Final = _Problem(
    f"is longer than {SHORT_NAME_MAX_LENGTH} characters. Shorten it.",
    f"are longer than {SHORT_NAME_MAX_LENGTH} characters. Shorten them.",
)
_NO_LETTERS: Final = _Problem(
    "has no letters. Write it in words, or delete the line.",
    "have no letters. Write them in words, or delete those lines.",
)
_UNSAVEABLE: Final = _Problem(
    "has a character that cannot be saved. Type the line again.",
    "have characters that cannot be saved. Type those lines again.",
)


_LISTS: Final = {
    "roles": _ListField("roles", "your roles", ROLES_MAX_COUNT),
    "companies_to_avoid": _ListField(
        "companies", "your companies to avoid", COMPANIES_TO_AVOID_MAX_COUNT
    ),
    "cities": _ListField("cities", "your cities", CITIES_MAX_COUNT),
}
_CHOICE_MESSAGES: Final = {
    "levels": CHOOSE_LEVELS,
    "workplaces": CHOOSE_WORKPLACE,
    "open_to_relocation": SAY_WHETHER_TO_MOVE,
}


def check_job_preferences(form: JobPreferencesForm) -> JobPreferences | RefusedForm:
    lines = {
        "roles": _filled_lines(form.roles),
        "companies_to_avoid": _filled_lines(form.companies_to_avoid),
        "cities": _filled_lines(form.cities),
    }
    listed = {
        name: tuple(line.text for line in typed[: _LISTS[name].lines_read + 1])
        for name, typed in lines.items()
    }
    try:
        return JobPreferences.model_validate(
            {
                **listed,
                "levels": form.levels,
                "workplaces": form.workplaces,
                "open_to_relocation": _YES_NO.get(form.open_to_relocation),
            }
        )
    except ValidationError as refused:
        return _refusal(refused.errors(), lines)


def filled_job_preferences_form(preferences: JobPreferences | None) -> JobPreferencesForm:
    if preferences is None:
        return JobPreferencesForm()
    return JobPreferencesForm(
        roles="\n".join(preferences.roles),
        levels=tuple(preferences.levels),
        companies_to_avoid="\n".join(preferences.companies_to_avoid),
        workplaces=tuple(preferences.workplaces),
        cities="\n".join(preferences.cities),
        open_to_relocation="yes" if preferences.open_to_relocation else "no",
    )


def _filled_lines(typed: str) -> tuple[_Line, ...]:
    return tuple(
        _Line(number, text)
        for number, text in enumerate(_LINE_END.split(typed), start=1)
        if text.strip()
    )


def _refusal(found: Sequence[ErrorDetails], lines: dict[str, tuple[_Line, ...]]) -> RefusedForm:
    by_field: dict[str, list[ErrorDetails]] = {}
    for error in found:
        by_field.setdefault(str(error["loc"][0]), []).append(error)
    errors: dict[str, tuple[str, ...]] = {}
    for name in JobPreferencesForm.model_fields:
        if name not in by_field:
            continue
        if name in _LISTS:
            errors[name] = _list_messages(_LISTS[name], lines[name], by_field[name])
        else:
            errors[name] = (_CHOICE_MESSAGES[name],)
    return RefusedForm(errors)


def _list_messages(
    listed: _ListField, lines: tuple[_Line, ...], found: Sequence[ErrorDetails]
) -> tuple[str, ...]:
    if not lines:
        return (NO_ROLE,)
    wrong = [(lines[int(error["loc"][1])], error) for error in found if len(error["loc"]) > 1]
    if not wrong or len(lines) > listed.lines_read:
        return (f"Enter no more than {listed.max_count} {listed.plural}.",)
    lines_by_problem: dict[_Problem, list[_Line]] = {}
    for line, error in wrong:
        lines_by_problem.setdefault(_problem(line, error["type"]), []).append(line)
    return tuple(
        _lines_message(listed, problem, affected) for problem, affected in lines_by_problem.items()
    )


def _problem(line: _Line, error_type: str) -> _Problem:
    if error_type in TOO_LONG_TYPES:
        return _TOO_LONG
    if not any(character.isalpha() for character in line.text):
        return _NO_LETTERS
    return _UNSAVEABLE


def _lines_message(listed: _ListField, problem: _Problem, lines: Sequence[_Line]) -> str:
    if len(lines) == 1:
        [line] = lines
        quote = _quote(line.text)
        aside = f", {quote}," if quote else ""
        return f"Line {line.number} of {listed.subject}{aside} {problem.of_one}"
    return f"Lines {_named(lines)} of {listed.subject} {problem.of_many}"


def _named(lines: Sequence[_Line]) -> str:
    named = [_numbered_quote(line) for line in lines[:LINES_NAMED]]
    if len(lines) > LINES_NAMED:
        named.append(f"{len(lines) - LINES_NAMED} more")
    *first, last = named
    return f"{', '.join(first)} and {last}" if first else last


def _numbered_quote(line: _Line) -> str:
    quote = _quote(line.text)
    return f"{line.number} ({quote})" if quote else str(line.number)


def _quote(typed: str) -> str | None:
    text = clean_text(typed)
    if not text:
        return None
    if len(text) > QUOTE_MAX_LENGTH:
        text = f"{text[:QUOTE_MAX_LENGTH].rstrip()}…"
    return f"“{_ISOLATE}{text}{_END_ISOLATE}”"
