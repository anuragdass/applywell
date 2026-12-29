import pytest

from applywell.schemas.career import (
    CareerForm,
    CareerValue,
    Certification,
    CertificationForm,
    Education,
    EducationForm,
    Job,
    JobForm,
    Language,
    LanguageForm,
    Link,
    LinkForm,
    Skill,
    SkillForm,
)
from applywell.schemas.resume_facts import PartialDate
from applywell.web.career_form import (
    CHOOSE_LEVEL,
    CHOOSE_LINK_KIND,
    CURRENT_AND_ENDED,
    ENDS_BEFORE_START,
    NO_ADDRESS,
    NO_NAME,
    NO_NAME_GIVEN,
    NOT_A_WEB_ADDRESS,
    POINTS_TOO_LONG,
    TOO_MANY_POINTS,
    UNSAVEABLE_CHARACTER,
    UNUSABLE,
    UNUSABLE_NAME,
    check_career_form,
    filled_career_form,
)
from applywell.web.refused_form import RefusedForm

HINDI = "बागवानी और पौधों की देखभाल"
ARABIC = "مهندس برمجيات"
POINTS = tuple(f"Point number {number}" for number in range(40))


@pytest.mark.parametrize(
    "value",
    [
        Job(title="Gardener"),
        Job(employer=HINDI, start=PartialDate(year=2019, month=None)),
        Job(title=ARABIC, start=PartialDate(year=2019, month=3), current=True, highlights=POINTS),
        Job(
            title="<b>Gardener</b>",
            employer="Orchard & Sons",
            location="Pune",
            start=PartialDate(year=2019, month=None),
            end=PartialDate(year=2022, month=12),
        ),
        Education(field="Botany"),
        Education(
            institution="Hillside College",
            degree="BSc",
            field="Botany",
            start=PartialDate(year=2012, month=7),
            end=PartialDate(year=2015, month=None),
            result="First class",
        ),
        Skill(name=HINDI),
        Certification(name="First Aid"),
        Language(name="हिन्दी"),
        Link(link_kind="other", url="https://example.com/a?b=c"),
        Job(title="Gardener", highlights=tuple(f"Point {number}" for number in range(200))),
        Job(title="Gardener", highlights=tuple("a" * 2000 for _ in range(20))),
    ],
)
def test_a_form_filled_from_a_value_gives_it_back_exactly(value: CareerValue) -> None:
    assert check_career_form(filled_career_form(value)) == value


def test_one_point_stands_on_each_line_and_blank_lines_are_left_out() -> None:
    form = JobForm(title="Gardener", highlights="\r\nPruned\r\n  \r\n\nGrafted\nPlanted\n\n")

    assert check_career_form(form) == Job(
        title="Gardener", highlights=("Pruned", "Grafted", "Planted")
    )


def test_the_level_of_a_degree_is_chosen_and_shown_again() -> None:
    study = Education(degree="B.Tech", level="bachelor")

    assert check_career_form(EducationForm(degree="B.Tech", level="bachelor")) == study
    assert check_career_form(filled_career_form(study)) == study


def test_an_empty_box_is_no_value() -> None:
    form = EducationForm(institution="  ", degree="BSc", field="", result=" ")

    assert check_career_form(form) == Education(degree="BSc")


@pytest.mark.parametrize(
    ("form", "errors"),
    [
        (JobForm(location="Pune"), {"title": (NO_NAME["job"][1],)}),
        (EducationForm(degree="BSc", level="wizard"), {"level": (CHOOSE_LEVEL,)}),
        (EducationForm(result="First"), {"institution": (NO_NAME["education"][1],)}),
        (
            JobForm(title="Gardener", start_year="2020", end_year="2019"),
            {"end_year": (ENDS_BEFORE_START,)},
        ),
        (
            EducationForm(
                degree="BSc",
                start_year="2020",
                start_month="5",
                end_year="2020",
                end_month="4",
            ),
            {"end_year": (ENDS_BEFORE_START,)},
        ),
        (
            JobForm(title="Gardener", current="yes", end_year="2020"),
            {"current": (CURRENT_AND_ENDED,)},
        ),
        (
            JobForm(title="Gardener", start_month="3"),
            {"start_year": ("Enter the start year, or set the start month to “Not known”.",)},
        ),
        (
            JobForm(title="Gardener", start_year="1949", end_year="20x0"),
            {
                "start_year": ("Enter the start year in figures, from 1950 to 2099.",),
                "end_year": ("Enter the end year in figures, from 1950 to 2099.",),
            },
        ),
        (
            JobForm(title="Gardener", start_month="13", start_year="2020"),
            {"start_month": ("Choose the start month from the list.",)},
        ),
        (
            JobForm(end_year="2100"),
            {
                "title": (NO_NAME["job"][1],),
                "end_year": ("Enter the end year in figures, from 1950 to 2099.",),
            },
        ),
        (
            JobForm(title="t" * 201, employer="--", location="l" * 101),
            {
                "title": ("Use no more than 200 characters.",),
                "employer": (UNUSABLE,),
                "location": ("Use no more than 100 characters.",),
            },
        ),
        (JobForm(title="t" * 900), {"title": ("Use no more than 200 characters.",)}),
        (
            JobForm(location="Pune", highlights="***"),
            {
                "title": (NO_NAME["job"][1],),
                "highlights": (
                    "Line 1 of what you did, “\u2068***\u2069”, has no letters. "
                    "Write it in words, or delete the line.",
                ),
            },
        ),
        (
            JobForm(current="yes", start_year="2021", end_year="2020"),
            {
                "title": (NO_NAME["job"][1],),
                "end_year": (ENDS_BEFORE_START,),
                "current": (CURRENT_AND_ENDED,),
            },
        ),
        (
            EducationForm(start_year="2021", end_year="2020"),
            {"institution": (NO_NAME["education"][1],), "end_year": (ENDS_BEFORE_START,)},
        ),
        (JobForm(title="Gardener\x02"), {"title": (UNSAVEABLE_CHARACTER,)}),
        (SkillForm(name="Prun\x07ing"), {"name": (UNSAVEABLE_CHARACTER,)}),
        (
            LinkForm(link_kind="other", url="example.com/\x07a"),
            {"url": (UNSAVEABLE_CHARACTER,)},
        ),
        (
            JobForm(title="Gardener", highlights="Pruned trees\x07 well"),
            {
                "highlights": (
                    "Line 1 of what you did, “\u2068Pruned trees well\u2069”, has a character "
                    "that cannot be saved. Type the line again.",
                )
            },
        ),
        (SkillForm(), {"name": (NO_NAME_GIVEN,)}),
        (LanguageForm(name="!!"), {"name": (UNUSABLE_NAME,)}),
        (SkillForm(name="s" * 101), {"name": ("Use no more than 100 characters.",)}),
        (CertificationForm(name="c" * 201), {"name": ("Use no more than 200 characters.",)}),
        (LinkForm(link_kind="other", url=""), {"url": (NO_ADDRESS,)}),
        (LinkForm(link_kind="other", url="not an address"), {"url": (NOT_A_WEB_ADDRESS,)}),
        (LinkForm(link_kind="other", url="javascript:alert(1)"), {"url": (NOT_A_WEB_ADDRESS,)}),
        (
            LinkForm(link_kind="other", url="example.com/" + "a" * 2000),
            {"url": ("Use no more than 2000 characters.",)},
        ),
        (LinkForm(url="example.com"), {"link_kind": (CHOOSE_LINK_KIND,)}),
    ],
)
def test_what_is_wrong_is_said_at_its_field(
    form: CareerForm, errors: dict[str, tuple[str, ...]]
) -> None:
    refused = check_career_form(form)

    assert isinstance(refused, RefusedForm)
    assert refused.errors == errors
    assert list(refused.errors) == list(errors)


def test_refused_points_are_named_by_their_line_in_a_few_messages() -> None:
    bad = "\n".join(["Pruned", "", "a" * 2001, "***", "--", "++", "==", "??"])

    refused = check_career_form(JobForm(title="Gardener", highlights=bad))

    assert isinstance(refused, RefusedForm)
    too_long, no_letters = refused.errors["highlights"]
    assert too_long.startswith("Line 3 of what you did, “")
    assert too_long.endswith("is longer than 2000 characters. Shorten it.")
    assert no_letters.startswith("Lines 4 (“\u2068***\u2069”), 5 (")
    assert "and 2 more of what you did have no letters." in no_letters


@pytest.mark.parametrize(
    ("highlights", "message"),
    [
        ("A point\n" * 201, TOO_MANY_POINTS),
        ("-\n" * 100_000, TOO_MANY_POINTS),
        (("a" * 2000 + "\n") * 20 + "one more", POINTS_TOO_LONG),
        ("a" + " " * 160_000, POINTS_TOO_LONG),
    ],
)
def test_more_than_one_job_holds_is_refused_in_one_sentence(highlights: str, message: str) -> None:
    refused = check_career_form(JobForm(title="Gardener", highlights=highlights))

    assert isinstance(refused, RefusedForm)
    assert refused.errors == {"highlights": (message,)}


def test_blank_lines_are_not_counted_as_points() -> None:
    value = check_career_form(JobForm(title="Gardener", highlights="A point\n\n" * 200))

    assert isinstance(value, Job)
    assert len(value.highlights) == 200


@pytest.mark.parametrize("year", ["२०१९", "\uff12\uff10\uff11\uff19", " 2019 "])
def test_a_year_in_the_figures_of_another_script_is_read(year: str) -> None:
    value = check_career_form(JobForm(title="Gardener", start_year=year))

    assert value == Job(title="Gardener", start=PartialDate(year=2019, month=None))


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        (
            "example.com/p?next=https://example.org",
            "https://example.com/p?next=https://example.org",
        ),
        ("HTTP://example.com/a", "HTTP://example.com/a"),
    ],
)
def test_an_address_that_holds_another_address_is_a_web_address(typed: str, address: str) -> None:
    value = check_career_form(LinkForm(link_kind="other", url=typed))

    assert value == Link(link_kind="other", url=address)
