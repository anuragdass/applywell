"""Between a form for work or study as it is typed and the value the profile keeps."""

import unicodedata
from collections.abc import Sequence
from typing import Final, Literal, assert_never

from pydantic import TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from applywell.schemas.career import (
    HIGHLIGHT_MAX_LENGTH,
    HIGHLIGHTS_MAX_CHARACTERS,
    HIGHLIGHTS_MAX_COUNT,
    URL_MAX_LENGTH,
    CareerForm,
    CareerRule,
    CareerValue,
    Certification,
    CertificationForm,
    Education,
    EducationForm,
    Highlights,
    Job,
    JobForm,
    Language,
    LanguageForm,
    Link,
    LinkForm,
    Skill,
    SkillForm,
)
from applywell.schemas.profile_text import (
    NAME_MAX_LENGTH,
    SHORT_NAME_MAX_LENGTH,
    UNSTORABLE_TEXT,
)
from applywell.schemas.resume_facts import FIRST_YEAR, LAST_YEAR, PartialDate
from applywell.web.refused_form import TOO_LONG_TYPES, RefusedForm
from applywell.web.typed_lines import (
    NO_LETTERS,
    UNSAVEABLE,
    Line,
    Problem,
    filled_lines,
    lines_message,
    too_long,
)

type Side = Literal["start", "end"]
type Errors = dict[str, tuple[str, ...]]

STILL_THERE: Final = "yes"

NO_NAME: Final[dict[str, tuple[str, str]]] = {
    "job": ("title", "Enter a job title or an employer."),
    "education": ("institution", "Enter a school or college, a degree or a subject."),
}
ENDS_BEFORE_START = "The end is before the start. Check both dates."
CURRENT_AND_ENDED = "Untick “I still work here”, or clear the end month and year."
CHOOSE_LINK_KIND = "Choose what kind of link this is."
NOT_A_WEB_ADDRESS = "Enter a web address, such as example.com/your-name."
NO_ADDRESS = "Enter the web address."
NO_NAME_GIVEN = "Enter the name."
UNUSABLE = "Use at least one letter or number, or leave this empty."
UNUSABLE_NAME = "Use at least one letter or number."
UNSAVEABLE_CHARACTER = "This has a character that cannot be saved. Type it again."
TOO_MANY_POINTS = f"Enter no more than {HIGHLIGHTS_MAX_COUNT} points."
POINTS_TOO_LONG = (
    f"All the points together can be {HIGHLIGHTS_MAX_CHARACTERS:,} characters at most. "
    "Shorten them."
)
_POINTS_SUBJECT: Final = "what you did"
_LONGEST_YEAR: Final = 4

_LONGEST: Final = {
    "title": NAME_MAX_LENGTH,
    "employer": NAME_MAX_LENGTH,
    "location": SHORT_NAME_MAX_LENGTH,
    "institution": NAME_MAX_LENGTH,
    "degree": NAME_MAX_LENGTH,
    "field": NAME_MAX_LENGTH,
    "result": SHORT_NAME_MAX_LENGTH,
    "url": URL_MAX_LENGTH,
}
_POINTS: TypeAdapter[tuple[str, ...]] = TypeAdapter(Highlights)
_RULES: TypeAdapter[tuple[CareerRule, ...]] = TypeAdapter(tuple[CareerRule, ...])
_LONGEST_NAME: Final = {
    "skill": SHORT_NAME_MAX_LENGTH,
    "certification": NAME_MAX_LENGTH,
    "language": SHORT_NAME_MAX_LENGTH,
}


def check_career_form(form: CareerForm) -> CareerValue | RefusedForm:
    errors: Errors = {}
    value: CareerValue | None = None
    try:
        value = _value(form, errors)
    except ValidationError as refused:
        for error in refused.errors():
            for field, message in _explained(form, error):
                errors[field] = (message,)
    if value and not errors:
        return value
    return RefusedForm({name: errors[name] for name in type(form).model_fields if name in errors})


def filled_career_form(value: CareerValue) -> CareerForm:
    match value:
        case Job():
            start_month, start_year = _typed_date(value.start)
            end_month, end_year = _typed_date(value.end)
            return JobForm(
                title=value.title or "",
                employer=value.employer or "",
                location=value.location or "",
                start_month=start_month,
                start_year=start_year,
                end_month=end_month,
                end_year=end_year,
                current=STILL_THERE if value.current else "",
                highlights="\n".join(value.highlights),
            )
        case Education():
            start_month, start_year = _typed_date(value.start)
            end_month, end_year = _typed_date(value.end)
            return EducationForm(
                institution=value.institution or "",
                degree=value.degree or "",
                field=value.field or "",
                start_month=start_month,
                start_year=start_year,
                end_month=end_month,
                end_year=end_year,
                result=value.result or "",
            )
        case Skill():
            return SkillForm(name=value.name)
        case Certification():
            return CertificationForm(name=value.name)
        case Language():
            return LanguageForm(name=value.name)
        case Link():
            return LinkForm(link_kind=value.link_kind, url=value.url)
        case _:
            assert_never(value)


def _value(form: CareerForm, errors: Errors) -> CareerValue:
    """What cannot be read is left out, so that what else is wrong is said with it."""
    match form:
        case JobForm():
            return Job.model_validate(
                {
                    "title": _optional(form.title),
                    "employer": _optional(form.employer),
                    "location": _optional(form.location),
                    "start": _date(form.start_month, form.start_year, "start", errors),
                    "end": _date(form.end_month, form.end_year, "end", errors),
                    "current": form.current == STILL_THERE,
                    "highlights": _points(form.highlights, errors),
                }
            )
        case EducationForm():
            return Education.model_validate(
                {
                    "institution": _optional(form.institution),
                    "degree": _optional(form.degree),
                    "field": _optional(form.field),
                    "start": _date(form.start_month, form.start_year, "start", errors),
                    "end": _date(form.end_month, form.end_year, "end", errors),
                    "result": _optional(form.result),
                }
            )
        case SkillForm():
            return Skill(name=form.name)
        case CertificationForm():
            return Certification(name=form.name)
        case LanguageForm():
            return Language(name=form.name)
        case LinkForm():
            return Link.model_validate({"link_kind": form.link_kind, "url": form.url})
        case _:
            assert_never(form)


def _optional(text: str) -> str | None:
    return text if text.strip() else None


def _points(typed: str, errors: Errors) -> tuple[str, ...]:
    lines = filled_lines(typed, HIGHLIGHTS_MAX_COUNT + 1)
    try:
        return _POINTS.validate_python(tuple(line.text for line in lines))
    except ValidationError as refused:
        errors["highlights"] = _point_messages(lines, refused.errors())
        return ()


def _point_messages(lines: Sequence[Line], found: Sequence[ErrorDetails]) -> tuple[str, ...]:
    """One message for each kind of problem, however many lines have it."""
    lines_by_problem: dict[Problem, list[Line]] = {}
    for error in found:
        match error["type"]:
            case "too_many_points":
                return (TOO_MANY_POINTS,)
            case "points_too_long":
                return (POINTS_TOO_LONG,)
        line = lines[int(error["loc"][0])]
        lines_by_problem.setdefault(_point_problem(error["type"]), []).append(line)
    return tuple(
        lines_message(_POINTS_SUBJECT, problem, affected)
        for problem, affected in lines_by_problem.items()
    )


def _point_problem(error_type: str) -> Problem:
    if error_type in TOO_LONG_TYPES:
        return too_long(HIGHLIGHT_MAX_LENGTH)
    return UNSAVEABLE if error_type == UNSTORABLE_TEXT else NO_LETTERS


def _date(month: str, year: str, side: Side, errors: Errors) -> PartialDate | None:
    if not year.strip():
        if month:
            errors[f"{side}_year"] = (
                f"Enter the {side} year, or set the {side} month to “Not known”.",
            )
        return None
    try:
        return PartialDate.model_validate(
            {"year": _in_western_figures(year.strip()), "month": month or None}
        )
    except ValidationError as refused:
        for error in refused.errors():
            if error["loc"] == ("month",):
                errors[f"{side}_month"] = (f"Choose the {side} month from the list.",)
            else:
                errors[f"{side}_year"] = (
                    f"Enter the {side} year in figures, from {FIRST_YEAR} to {LAST_YEAR}.",
                )
        return None


def _in_western_figures(year: str) -> str:
    """A year in the figures of another script, such as Devanagari, is the same year."""
    if len(year) > _LONGEST_YEAR:
        return year
    return "".join(str(unicodedata.decimal(figure, figure)) for figure in year)


def _typed_date(date: PartialDate | None) -> tuple[str, str]:
    if date is None:
        return "", ""
    return str(date.month or ""), str(date.year)


def _explained(form: CareerForm, error: ErrorDetails) -> tuple[tuple[str, str], ...]:
    """The fields at which a refusal of the profile's is said, and in which words."""
    if error["type"] == "broken_rules":
        rules = _RULES.validate_python(error["ctx"]["rules"])
        return tuple(_rule_message(form, rule) for rule in rules)
    field = str(error["loc"][0])
    return ((field, _field_message(form, field, error)),)


def _rule_message(form: CareerForm, rule: CareerRule) -> tuple[str, str]:
    match rule:
        case "no_name":
            return NO_NAME[form.kind]
        case "ends_before_start":
            return "end_year", ENDS_BEFORE_START
        case "current_and_ended":
            return "current", CURRENT_AND_ENDED
        case _:
            assert_never(rule)


def _field_message(form: CareerForm, field: str, error: ErrorDetails) -> str:
    too_long_typed = error["type"] in TOO_LONG_TYPES
    match field:
        case _ if error["type"] == UNSTORABLE_TEXT:
            message = UNSAVEABLE_CHARACTER
        case "link_kind":
            message = CHOOSE_LINK_KIND
        case "name":
            message = _name_message(form, too_long_typed)
        case _ if too_long_typed:
            message = f"Use no more than {_LONGEST[field]} characters."
        case "url" if isinstance(form, LinkForm):
            message = NOT_A_WEB_ADDRESS if form.url.strip() else NO_ADDRESS
        case _:
            message = UNUSABLE
    return message


def _name_message(form: CareerForm, too_long_typed: bool) -> str:
    if too_long_typed:
        return f"Use no more than {_LONGEST_NAME[form.kind]} characters."
    typed = isinstance(form, SkillForm | CertificationForm | LanguageForm) and form.name.strip()
    return UNUSABLE_NAME if typed else NO_NAME_GIVEN
