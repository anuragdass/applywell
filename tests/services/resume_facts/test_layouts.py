"""Generated resumes in many layouts, answered correctly and with the entries mixed up."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import combinations, permutations

import pytest

from applywell.schemas.resume_facts import CheckedResume, Doubt
from tests.services.resume_facts.claims import check, entry, month

JOBS = (
    {"title": "Head Cook", "employer": "Globex", "place": "Jaipur", "dates": "2019 - 2023"},
    {"title": "Line Cook", "employer": "Initech", "place": "Pune", "dates": "2015 - 2018"},
    {"title": "Porter", "employer": "Umbrella Inn", "place": "Kochi", "dates": "2012 - 2014"},
)
STUDIES = (
    {"degree": "B.Com", "institution": "Lake University", "result": "72%", "dates": "2017"},
    {"degree": "Class XII", "institution": "Town School", "result": "81%", "dates": "2014"},
)
BODIES = {
    "none": (),
    "bullets": ("- Cut waste by a third in 2016.", "- Trained new staff."),
    "plain": ("Ran the evening shift.",),
}
SHAPES = (
    *(tuple((part,) for part in order) for order in permutations(("title", "employer", "dates"))),
    (("employer", "dates"), ("title",)),
    (("title", "dates"), ("employer",)),
    (("employer",), ("place",), ("title",), ("dates",)),
    (("title",), ("employer",), ("place",), ("dates",)),
    (("title", "employer"), ("dates",)),
)
STUDY_SHAPES = (
    *(tuple((part,) for part in order) for order in permutations(STUDIES[0])),
    (("institution", "dates"), ("degree",), ("result",)),
    (("institution",), ("degree", "dates"), ("result",)),
)
type Truth = dict[str, str]


@dataclass(frozen=True)
class Layout:
    text: str
    claims: list[dict[str, object]]


def written(
    records: Sequence[Truth],
    shape: tuple[tuple[str, ...], ...],
    body: tuple[str, ...],
    blank: bool,
) -> Layout:
    lines = ["A Person", ""]
    claims: list[dict[str, object]] = []
    for record in records:
        first = len(lines) + 1
        employer_line = 0
        for parts in shape:
            if "employer" in parts:
                employer_line = len(lines) + 1
            lines.append(", ".join(record[part] for part in parts))
        bullets: list[list[int]] = []
        for line in body:
            lines.append(line)
            bullets.append([len(lines)])
        values: dict[str, object] = {key: value for key, value in record.items() if key != "place"}
        if any("place" in parts for parts in shape):
            values["location"] = record["place"]
        claims.append(entry(first, len(lines), employer_line, highlights=bullets, **values))
        if blank:
            lines.append("")
    return Layout("\n".join(lines), claims)


def job_layouts() -> Iterator[Layout]:
    for shape in SHAPES:
        for body in BODIES.values():
            for blank in (False, True):
                yield written(JOBS, shape, body, blank)


def study_layouts() -> Iterator[Layout]:
    for shape in STUDY_SHAPES:
        for blank in (False, True):
            yield written(STUDIES, shape, (), blank)


def jobs_of(result: CheckedResume) -> list[tuple[Truth, tuple[Doubt, ...]]]:
    return [
        (
            {
                "title": position.title or "",
                "employer": job.employer or "",
                "dates": f"{month(position.start)} - {month(position.end)}".strip(" -"),
            },
            position.doubts,
        )
        for job in result.experience
        for position in job.positions
    ]


def studies_of(result: CheckedResume) -> list[tuple[Truth, tuple[Doubt, ...]]]:
    return [
        (
            {
                "degree": study.degree or "",
                "institution": study.institution or "",
                "result": study.result or "",
                "dates": month(study.end),
            },
            study.doubts,
        )
        for study in result.education
    ]


def truth(record: Truth) -> Truth:
    return {key: value for key, value in record.items() if key != "place"}


def test_a_correct_answer_loses_nothing_changes_nothing_and_has_no_doubts() -> None:
    for layout in job_layouts():
        result = check(layout.text, experience=layout.claims)

        assert jobs_of(result) == [(truth(record), ()) for record in JOBS], layout.text
        assert result.dropped == (), layout.text
    for layout in study_layouts():
        result = check(layout.text, education=layout.claims)

        assert studies_of(result) == [(record, ()) for record in STUDIES], layout.text
        assert result.dropped == (), layout.text


def swapped(layout: Layout, *keys: str) -> Iterator[list[dict[str, object]]]:
    """The answer with these parts of two entries exchanged."""
    for one, other in combinations(range(len(layout.claims)), 2):
        claims = [dict(claim) for claim in layout.claims]
        for key in keys:
            claims[one][key], claims[other][key] = (
                layout.claims[other][key],
                layout.claims[one][key],
            )
        yield claims


def assert_nothing_false_passes(
    found: list[tuple[Truth, tuple[Doubt, ...]]], records: Sequence[Truth], text: str
) -> None:
    """Every value of an entry without doubts belongs to one and the same true entry."""
    for values, doubts in found:
        given = {key: value for key, value in values.items() if value}
        assert doubts or any(given.items() <= record.items() for record in records), (text, values)


@pytest.mark.parametrize(
    "keys",
    [
        ("title",),
        ("dates",),
        ("employer",),
        ("employer", "employer_line"),
        ("first_line", "last_line"),
        ("title", "dates"),
    ],
    ids="+".join,
)
def test_jobs_mixed_up_between_entries_are_refused_or_marked(keys: tuple[str, ...]) -> None:
    for layout in job_layouts():
        for claims in swapped(layout, *keys):
            found = jobs_of(check(layout.text, experience=claims))

            assert_nothing_false_passes(found, [truth(record) for record in JOBS], layout.text)


@pytest.mark.parametrize("key", ["degree", "institution", "result", "dates"])
def test_courses_mixed_up_between_entries_are_refused_or_marked(key: str) -> None:
    for layout in study_layouts():
        for claims in swapped(layout, key):
            found = studies_of(check(layout.text, education=claims))

            assert_nothing_false_passes(found, STUDIES, layout.text)


@pytest.mark.parametrize(
    ("text", "claim"),
    [
        (
            "Globex\nWe make anvils.\nTester\n2021 - 2023",
            entry(1, 4, 1, title="Tester", employer="Globex", dates="2021 - 2023"),
        ),
        (
            "Tester\nGlobex\nJan 2021 - Present (3 years 2 months)\nPune",
            entry(1, 4, 2, title="Tester", employer="Globex", dates="Jan 2021 - Present"),
        ),
        (
            "Tester, 2021 - 2023\nGlobex",
            entry(1, 2, 2, title="Tester", employer="Globex", dates="2021 - 2023"),
        ),
    ],
    ids=["description", "linkedin export", "employer below the title"],
)
def test_a_job_in_an_ordinary_layout_has_no_doubts(text: str, claim: dict[str, object]) -> None:
    [(values, doubts)] = jobs_of(check(text, experience=[claim]))

    assert values["employer"] == "Globex"
    assert doubts == ()


def test_a_score_on_its_own_line_is_no_doubt() -> None:
    claim = entry(1, 3, degree="B.Tech", result="CGPA: 8.5/10", dates="2019")

    [(values, doubts)] = studies_of(
        check("Lake University\nB.Tech, 2019\nCGPA: 8.5/10", education=[claim])
    )

    assert (values["result"], doubts) == ("8.5/10", ())
