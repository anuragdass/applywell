"""Short ways to build what a resume reading proves, for an invented person."""

from applywell.schemas.resume_facts import (
    CheckedResume,
    Doubt,
    DoubtedFact,
    EducationFact,
    EmploymentFact,
    Evidence,
    Fact,
    LinkFact,
    LinkKind,
    PartialDate,
    PositionFact,
)


def quote(text: str) -> Evidence:
    return Evidence(text=text, start=0, end=len(text))


def named(value: str) -> Fact:
    return Fact(value=value, evidence=quote(value))


def skill(value: str, *doubts: Doubt) -> DoubtedFact:
    return DoubtedFact(value=value, evidence=quote(f"Skills: {value}"), doubts=doubts)


def link(url: str, kind: LinkKind = "other") -> LinkFact:
    return LinkFact(kind=kind, url=url, evidence=quote(url))


def position(
    title: str | None = "Gardener",
    *,
    location: str | None = None,
    start: int | None = None,
    highlights: tuple[str, ...] = (),
    doubts: tuple[Doubt, ...] = (),
) -> PositionFact:
    return PositionFact(
        title=title,
        location=location,
        start=None if start is None else PartialDate(year=start, month=None),
        end=None,
        current=False,
        evidence=quote(title or "A position"),
        highlights=tuple(named(text) for text in highlights),
        doubts=doubts,
    )


def employment(
    employer: str | None = "Orchard Works",
    *positions: PositionFact,
    may_include_place: bool = False,
) -> EmploymentFact:
    return EmploymentFact(
        employer=employer,
        employer_may_include_place=may_include_place,
        # As a reading has it: the entry's own quote where that names the employer.
        evidence=positions[0].evidence if positions else quote(employer or "An employer"),
        positions=positions,
    )


def study(
    institution: str | None = "Hillside College",
    *,
    degree: str | None = None,
    field: str | None = None,
    result: str | None = None,
    doubts: tuple[Doubt, ...] = (),
) -> EducationFact:
    return EducationFact(
        institution=institution,
        degree=degree,
        field=field,
        start=None,
        end=PartialDate(year=2015, month=6),
        result=result,
        evidence=quote(institution or degree or field or "A course"),
        doubts=doubts,
    )


def checked(**parts: tuple[object, ...]) -> CheckedResume:
    nothing: dict[str, object] = dict.fromkeys(("full_name", "email", "phone", "residence"))
    listed = (
        *("links", "experience", "education", "skills"),
        *("certifications", "languages", "achievements"),
    )
    return CheckedResume.model_validate(
        nothing | dict.fromkeys(listed, ()) | {"instructions_found": False, "dropped": ()} | parts
    )
