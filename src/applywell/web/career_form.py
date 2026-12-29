"""Between a form for work or study as it is typed and the value the profile keeps."""

import re
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from typing import Final, Literal, assert_never

from pydantic import TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from applywell.schemas.career import (
    ACHIEVEMENT_MAX_LENGTH,
    HIGHLIGHT_MAX_LENGTH,
    HIGHLIGHTS_MAX_CHARACTERS,
    HIGHLIGHTS_MAX_COUNT,
    URL_MAX_LENGTH,
    Achievement,
    AchievementForm,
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
from applywell.services.listed_names import list_places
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
type NameForm = SkillForm | CertificationForm | LanguageForm | AchievementForm


@dataclass(frozen=True)
class NameBox:
    """The box in which several of a kind are added, one on each line."""

    label: str
    hint: str
    subject: str
    plural: str
    separators: str = ""


_ONE_ON_EACH_LINE: Final = "One on each line."
_COMMAS_TOO: Final = f"{_ONE_ON_EACH_LINE} Commas separate them too."
_COMMAS: Final = ",;\u060c"
# Pasted lists are also parted by a bar, a bullet, a middle dot or a tab.
_SEPARATORS: Final = _COMMAS + "|\u2022\u00b7\t"
NAMES_PER_FORM_MAX: Final = 100
NAME_BOXES: Final[Mapping[str, NameBox]] = {
    "skill": NameBox("Skills", _COMMAS_TOO, "your skills", "skills", _SEPARATORS),
    # The name of a course or certificate often has a comma of its own.
    "certification": NameBox(
        "Courses and certificates", _ONE_ON_EACH_LINE, "your courses", "courses or certificates"
    ),
    "language": NameBox("Languages", _COMMAS_TOO, "your languages", "languages", _SEPARATORS),
    "achievement": NameBox(
        "Awards and achievements",
        f"{_ONE_ON_EACH_LINE} Say what it was and when, such as “Best Teacher Award, 2022”.",
        "your achievements",
        "awards or achievements",
    ),
}
# A dash only marks an item when a space follows, and a number when a space or a letter follows
# its dot or bracket: "-ism", "3D" and "2.5D" are names.
_LIST_SIGN: Final = re.compile(
    r"^(?:[\u00b7\u2022\u2023\u2043\u2219\u25aa\u25cf\u25e6]\s*"
    r"|(?:[*\-\u2013\u2014]|\d{1,3}[.)])(?:\s+|$)"
    r"|\d{1,3}[.)](?=[^\W\d_]))"
)

STILL_THERE: Final = "yes"

NO_NAME: Final[dict[str, tuple[str, str]]] = {
    "job": ("title", "Enter a job title or an employer."),
    "education": ("institution", "Enter a school or college, a degree or a subject."),
}
ENDS_BEFORE_START = "The end is before the start. Check both dates."
CURRENT_AND_ENDED = "Untick “I still work here”, or clear the end month and year."
CHOOSE_LINK_KIND = "Choose what kind of link this is."
CHOOSE_LEVEL = "Choose the level from the list."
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
_LONGEST_NAME: Final[Mapping[str, int]] = {
    "skill": SHORT_NAME_MAX_LENGTH,
    "certification": NAME_MAX_LENGTH,
    "language": SHORT_NAME_MAX_LENGTH,
    "achievement": ACHIEVEMENT_MAX_LENGTH,
}

_NAME_FORMS: Final[Mapping[str, type[NameForm]]] = {
    "skill": SkillForm,
    "certification": CertificationForm,
    "language": LanguageForm,
    "achievement": AchievementForm,
}
_NAMED_VALUES: Final[Mapping[str, type[Skill | Certification | Language | Achievement]]] = {
    "skill": Skill,
    "certification": Certification,
    "language": Language,
    "achievement": Achievement,
}
NAMES_FORM_MAX_LENGTH: Final = NAMES_PER_FORM_MAX * max(_LONGEST_NAME.values())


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


def check_new_entries(form: CareerForm) -> tuple[CareerValue, ...] | RefusedForm:
    """What a form to add by hand holds: several where its box takes one on each line."""
    match form:
        case SkillForm() | CertificationForm() | LanguageForm() | AchievementForm():
            return _check_names(form)
        case _:
            value = check_career_form(form)
            return value if isinstance(value, RefusedForm) else (value,)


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
                level=value.level or "",
                field=value.field or "",
                start_month=start_month,
                start_year=start_year,
                end_month=end_month,
                end_year=end_year,
                result=value.result or "",
            )
        case Skill() | Certification() | Language() | Achievement():
            return _NAME_FORMS[value.kind](name=value.name)
        case Link():
            return LinkForm(link_kind=value.link_kind, url=value.url)
        case _:
            assert_never(value)


def _check_names(form: NameForm) -> tuple[CareerValue, ...] | RefusedForm:
    box = NAME_BOXES[form.kind]
    too_many = f"Enter no more than {NAMES_PER_FORM_MAX} {box.plural} at a time."
    # Far more than so many names take, so that no more than this is ever split.
    if len(form.name) > 2 * NAMES_PER_FORM_MAX * _LONGEST_NAME[form.kind]:
        return _refused_name(too_many)
    lines = filled_lines(form.name, NAMES_PER_FORM_MAX + 1)
    names = tuple(islice(_names_on(lines, box.separators), NAMES_PER_FORM_MAX + 1))
    if len(lines) > NAMES_PER_FORM_MAX or len(names) > NAMES_PER_FORM_MAX:
        return _refused_name(too_many)
    if not names:
        return _refused_name(NO_NAME_GIVEN)
    values: list[CareerValue] = []
    refused: list[tuple[Line, str]] = []
    for name in names:
        try:
            values.append(_value(type(form)(name=name.text), {}))
        except ValidationError as error:
            refused.append((name, error.errors()[0]["type"]))
    if refused:
        longest = _LONGEST_NAME[form.kind]
        return _refused_name(*_line_messages(box.subject, longest, refused))
    return tuple(values)


def _names_on(lines: Sequence[Line], separators: str) -> Iterator[Line]:
    """Each name with the number of its line, without the sign that made it an item of a list."""
    for line in lines:
        for start, end in list_places(line.text, separators):
            if name := _without_list_sign(line.text[start:end].strip()):
                yield Line(line.number, name)


def _without_list_sign(name: str) -> str:
    sign = _LIST_SIGN.match(name)
    if sign is None:
        return name
    rest = name[sign.end() :]
    # A small letter right after the dot is part of a name, as in "3.js".
    return name if sign[0].endswith(".") and rest[:1].islower() else rest


def _refused_name(*messages: str) -> RefusedForm:
    return RefusedForm({"name": messages})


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
                    "level": _optional(form.level),
                    "field": _optional(form.field),
                    "start": _date(form.start_month, form.start_year, "start", errors),
                    "end": _date(form.end_month, form.end_year, "end", errors),
                    "result": _optional(form.result),
                }
            )
        case SkillForm() | CertificationForm() | LanguageForm() | AchievementForm():
            return _NAMED_VALUES[form.kind](name=form.name)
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
    refused: list[tuple[Line, str]] = []
    for error in found:
        match error["type"]:
            case "too_many_points":
                return (TOO_MANY_POINTS,)
            case "points_too_long":
                return (POINTS_TOO_LONG,)
        refused.append((lines[int(error["loc"][0])], error["type"]))
    return _line_messages(_POINTS_SUBJECT, HIGHLIGHT_MAX_LENGTH, refused)


def _line_messages(
    subject: str, longest: int, refused: Sequence[tuple[Line, str]]
) -> tuple[str, ...]:
    """One message for each kind of problem, however many lines have it."""
    lines_by_problem: dict[Problem, list[Line]] = {}
    for line, error_type in refused:
        lines_by_problem.setdefault(_line_problem(error_type, longest), []).append(line)
    return tuple(
        lines_message(subject, problem, affected) for problem, affected in lines_by_problem.items()
    )


def _line_problem(error_type: str, longest: int) -> Problem:
    if error_type in TOO_LONG_TYPES:
        return too_long(longest)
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
        case "level":
            message = CHOOSE_LEVEL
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
    typed = (
        isinstance(form, SkillForm | CertificationForm | LanguageForm | AchievementForm)
        and form.name.strip()
    )
    return UNUSABLE_NAME if typed else NO_NAME_GIVEN
