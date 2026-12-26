"""What a model is asked to copy out of a resume, and on which numbered lines it stands.

No single item can make the answer invalid: every check is made by code, fact by fact, so that one
bad item costs only that item. A provider that enforces a schema would otherwise refuse the whole
answer. A list far longer than any resume needs is the exception: it is not a copy.
"""

from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    model_validator,
)


def _as_text(value: object) -> str:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def _as_line(value: object) -> int:
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value.strip())
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _as_list(value: object) -> object:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _as_object(value: object) -> object:
    return value if isinstance(value, dict | BaseModel) else {}


def _as_objects(value: object) -> object:
    return [_as_object(item) for item in value] if isinstance(value, list) else []


def _as_optional_object(value: object) -> object:
    return None if value is None else _as_object(value)


def _without_noise(schema: dict[str, JsonValue]) -> None:
    match schema.get("properties"):
        case dict() as properties:
            for field in properties.values():
                if isinstance(field, dict):
                    # Both repeat what the schema says, and every call pays for them.
                    field.pop("default", None)
                    field.pop("title", None)


def _at_most[ItemT](limit: int) -> AfterValidator:
    # Checked here and not sent as `maxItems`, which not every provider's strict mode takes.
    def check(items: list[ItemT]) -> list[ItemT]:
        if len(items) > limit:
            raise ValueError(f"has more than {limit} items")
        return items

    return AfterValidator(check)


Text = Annotated[str, BeforeValidator(_as_text)]
Line = Annotated[int, BeforeValidator(_as_line)]
LineNumbers = Annotated[list[Line], BeforeValidator(_as_list), _at_most(20)]
Highlights = Annotated[list[LineNumbers], BeforeValidator(_as_list), _at_most(80)]
Names = Annotated[list[Text], BeforeValidator(_as_list), _at_most(200)]
MAX_NAMES_IN_ALL = 600
Objects = BeforeValidator(_as_objects)
OptionalObject = BeforeValidator(_as_optional_object)

DATES = 'Date text exactly as written, such as "Mar 2022 - Present"'
FIRST_LINE = "Line where this entry starts"
LAST_LINE = "Its last line, before any other entry"


class Answer(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, json_schema_extra=_without_noise)


class StatedValue(Answer):
    """One fact and the line it is written on."""

    value: Text = Field(default="", description="The fact alone")
    line: Line = Field(default=0)


class Place(Answer):
    """Where the person lives."""

    city: Text = Field(default="", description="City alone, without state or country")
    country: Text = Field(default="", description="Country, only if written")
    line: Line = Field(default=0)


class Link(Answer):
    """One of the person's own web links."""

    kind: Text = Field(default="", description="linkedin, github, portfolio or other")
    url: Text = Field(default="", description="The address")
    line: Line = Field(default=0)


class Position(Answer):
    """One job title held with one employer."""

    first_line: Line = Field(default=0, description=FIRST_LINE)
    last_line: Line = Field(default=0, description=LAST_LINE)
    employer_line: Line = Field(
        default=0,
        description="Line naming the employer, even above this entry; 0 if none",
    )
    employer: Text = Field(
        default="", description="Employer's name alone, without city, dates or title"
    )
    title: Text = Field(default="", description="Job title alone, without employer or dates")
    location: Text = Field(default="", description="Job's place alone")
    dates: Text = Field(default="", description=DATES)
    highlights: Highlights = Field(
        default_factory=list,
        description="Line numbers of every duty or achievement in this job, one list for each, "
        "such as [[14], [15, 16]]. Leave out only those whose line starts with a mark such as "
        "• or -",
    )


class Education(Answer):
    """One course of study."""

    first_line: Line = Field(default=0, description=FIRST_LINE)
    last_line: Line = Field(default=0, description=LAST_LINE)
    institution: Text = Field(default="", description="School or university name alone")
    degree: Text = Field(default="", description='Qualification alone, such as "B.S."')
    field: Text = Field(
        default="", description="Subject studied, without the degree; not an exam board"
    )
    dates: Text = Field(default="", description=DATES)
    result: Text = Field(default="", description='Score alone, such as "3.8/4.0" or "91%"')


class NamedList(Answer):
    """Names that are written together, such as one line of skills."""

    lines: LineNumbers = Field(default_factory=list, description="Their line numbers")
    names: Names = Field(
        default_factory=list,
        description="Each name alone, never a group's label",
    )


class SkillList(Answer):
    """Where skills stand."""

    first_line: Line = Field(
        default=0, description="First line of a skills list, section or sentence naming skills"
    )
    last_line: Line = Field(default=0, description="Its last line")


class ResumeAnswer(Answer):
    """The facts a resume states about its owner, each with the lines it is written on."""

    full_name: Annotated[StatedValue | None, OptionalObject] = Field(
        default=None, description="The person's own name"
    )
    email: Annotated[StatedValue | None, OptionalObject] = Field(
        default=None, description="The person's own email address"
    )
    phone: Annotated[StatedValue | None, OptionalObject] = Field(
        default=None, description="The person's own phone number"
    )
    residence: Annotated[Place | None, OptionalObject] = Field(
        default=None, description="The person's own city, often beside their email or phone"
    )
    links: Annotated[list[Link], Objects, _at_most(20)] = Field(
        default_factory=list, description="Own links"
    )
    experience: Annotated[list[Position], Objects, _at_most(50)] = Field(
        default_factory=list,
        description="Work experience and internships, one item per title, in resume order",
    )
    education: Annotated[list[Education], Objects, _at_most(20)] = Field(
        default_factory=list, description="Education"
    )
    skills: Annotated[list[SkillList], Objects, _at_most(50)] = Field(
        default_factory=list, description="Where skills are listed or named"
    )
    certifications: Annotated[list[NamedList], Objects, _at_most(50)] = Field(
        default_factory=list, description="Certifications"
    )
    languages: Annotated[list[NamedList], Objects, _at_most(30)] = Field(
        default_factory=list, description="Spoken languages"
    )

    @model_validator(mode="after")
    def _names_are_few_in_all(self) -> Self:
        groups = (*self.certifications, *self.languages)
        if sum(len(group.names) for group in groups) > MAX_NAMES_IN_ALL:
            raise ValueError(f"has more than {MAX_NAMES_IN_ALL} names")
        return self


type ItemKind = Literal["skill", "spoken_language", "certification", "other"]


class ResumeItem(Answer):
    """One item of the lines, copied exactly as written."""

    text: str = Field(
        description="The item copied character for character, with its brackets; an item "
        "wrapped over two lines is written as one"
    )
    kind: ItemKind = Field(
        description="skill: a tool, technology, method or ability. spoken_language: a human "
        "language. certification: a certificate or licence. other: hobbies, awards, places, "
        "people, personal details, duties, anything else"
    )


class ResumeItems(Answer):
    """Every item in these resume lines."""

    items: Annotated[list[ResumeItem], _at_most(MAX_NAMES_IN_ALL)] = Field(
        description="All items in order. Group labels such as 'Databases:' or 'Tools & Equipment' "
        "and section headings are not items, unless the label itself is a skill, such as "
        "'Python: Django, Flask'"
    )
