import pytest
from pydantic import ValidationError

from applywell.schemas.career import (
    HIGHLIGHT_MAX_LENGTH,
    HIGHLIGHTS_MAX_COUNT,
    Achievement,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.profile import (
    EVIDENCE_MAX_LENGTH,
    ProposableValue,
    ProposedFact,
    ResumeProposals,
    SettledFact,
)
from applywell.schemas.profile_text import NAME_MAX_LENGTH, SHORT_NAME_MAX_LENGTH
from applywell.schemas.resume_facts import (
    CheckedResume,
    Doubt,
    DroppedFact,
    DropReason,
    Evidence,
    FactPart,
    PartialDate,
)
from applywell.services.fact_repeats import FORMER_VALUES_MAX, values_to_remember
from applywell.services.resume_proposals import not_yet_confirmed, resume_proposals
from tests.services.checked_resumes import (
    checked,
    employment,
    link,
    named,
    position,
    quote,
    skill,
    study,
)
from tests.services.resume_facts.claims import check, entry


def values(resume: CheckedResume) -> list[ProposableValue]:
    return [proposal.value for proposal in resume_proposals(resume).facts]


def refused(proposals: ResumeProposals) -> list[FactPart]:
    assert {drop.reason for drop in proposals.dropped} <= {DropReason.DOES_NOT_FIT_THE_PROFILE}
    return [drop.part for drop in proposals.dropped]


def confirmed(value: ProposableValue, *former_values: ProposableValue) -> SettledFact:
    return SettledFact(value=value, former_values=former_values)


@pytest.mark.parametrize(
    "resume",
    [
        checked(skills=(skill("[?] pruning"),)),
        checked(experience=(employment("Orchard [?]", position()),)),
        checked(experience=(employment("Orchard", position(highlights=("Led [?] people",))),)),
        checked(education=(study("Hillside College", degree="B.[?]"),)),
        checked(certifications=(named("First [?]"),)),
    ],
    ids=["skill", "employer", "point", "degree", "course"],
)
def test_a_value_with_a_word_that_could_not_be_read_is_in_doubt(resume: CheckedResume) -> None:
    [proposal] = resume_proposals(resume).facts

    assert Doubt.UNREADABLE_WORD in proposal.doubts


def test_each_thing_in_a_resume_is_one_proposal_in_the_resumes_order() -> None:
    resume = checked(
        experience=(
            employment(
                "Orchard Works",
                position("Head Gardener", start=2020, highlights=("Grew pears", "Led a team")),
                position("Gardener", location="Pune"),
            ),
            employment(None, position("Volunteer")),
        ),
        education=(study(degree="B.Sc", field="Botany", result="91%"),),
        skills=(skill("Pruning"), skill("Grafting")),
        certifications=(named("First Aid"),),
        languages=(named("Marathi"),),
        achievements=(skill("Best Gardener 2021", Doubt.MAY_NOT_BE_WHOLE),),
        links=(link("linkedin.com/in/asha-invented", "linkedin"),),
    )

    assert values(resume) == [
        Job(
            employer="Orchard Works",
            title="Head Gardener",
            start=PartialDate(year=2020, month=None),
            highlights=("Grew pears", "Led a team"),
        ),
        Job(employer="Orchard Works", title="Gardener", location="Pune"),
        Job(title="Volunteer"),
        Education(
            institution="Hillside College",
            degree="B.Sc",
            field="Botany",
            end=PartialDate(year=2015, month=6),
            result="91%",
        ),
        Skill(name="Pruning"),
        Skill(name="Grafting"),
        Certification(name="First Aid"),
        Language(name="Marathi"),
        Achievement(name="Best Gardener 2021"),
        Link(link_kind="linkedin", url="https://linkedin.com/in/asha-invented"),
    ]
    assert resume_proposals(resume).dropped == ()


def test_evidence_and_doubts_go_with_their_fact() -> None:
    gardener = position(doubts=(Doubt.LINES_SHARED,))
    spread = gardener.model_copy(update={"evidence": quote("Gardener\n2019 - 2022")})
    resume = checked(
        experience=(
            employment(
                "Orchard Works Pune",
                spread,
                may_include_place=True,
            ),
        ),
        education=(study(doubts=(Doubt.SEVERAL_DATES,)),),
        skills=(skill("Pruning", Doubt.MAY_BE_A_LABEL),),
    )

    job, course, ability = resume_proposals(resume).facts

    assert job.evidence == "Gardener\n2019 - 2022"
    assert job.doubts == (Doubt.LINES_SHARED, Doubt.EMPLOYER_MAY_INCLUDE_PLACE)
    assert course.doubts == (Doubt.SEVERAL_DATES,)
    assert (ability.evidence, ability.doubts) == ("Skills: Pruning", (Doubt.MAY_BE_A_LABEL,))


def test_an_employer_without_a_position_becomes_a_job_of_its_own() -> None:
    [proposal] = resume_proposals(
        checked(experience=(employment("Orchard Works", may_include_place=True),))
    ).facts

    assert proposal.value == Job(employer="Orchard Works")
    assert proposal.evidence == "Orchard Works"
    assert proposal.doubts == (Doubt.EMPLOYER_MAY_INCLUDE_PLACE,)


def test_names_of_every_script_and_shape_are_kept_apart() -> None:
    names = ("C", "C++", "C#", ".NET", "R", "5S", "401(k)", "बागवानी", "தமிழ்")

    assert values(checked(skills=tuple(map(skill, names)))) == [Skill(name=name) for name in names]


def test_a_name_written_twice_in_two_spellings_is_offered_once() -> None:
    resume = checked(
        skills=(skill("Grafting"), skill("GRAFTING"), skill("C++"), skill("c++")),
        languages=(named("Hindi"), named("hindi")),
        links=(link("https://www.Example.com/asha/"), link("example.com/asha")),
    )

    assert values(resume) == [
        Skill(name="Grafting"),
        Skill(name="C++"),
        Language(name="Hindi"),
        Link(link_kind="other", url="https://www.Example.com/asha/"),
    ]


def test_links_whose_paths_differ_only_in_letter_case_are_two() -> None:
    resume = checked(links=(link("https://bit.ly/3kPqRs"), link("https://bit.ly/3KpQrS")))
    offered = resume_proposals(resume).facts
    known = confirmed(Link(link_kind="other", url="https://bit.ly/3kPqRs"))

    assert [proposal.value for proposal in offered] == [
        Link(link_kind="other", url="https://bit.ly/3kPqRs"),
        Link(link_kind="other", url="https://bit.ly/3KpQrS"),
    ]
    assert not_yet_confirmed(offered, [known]) == offered[1:]


@pytest.mark.parametrize("doubted_first", [True, False])
def test_of_a_skill_written_twice_the_one_without_a_doubt_is_kept(doubted_first: bool) -> None:
    doubted, plain = skill("Grafting", Doubt.MAY_BE_A_LABEL), skill("GRAFTING")
    writings = (doubted, plain) if doubted_first else (plain, doubted)

    kept, other = resume_proposals(checked(skills=(*writings, skill("Pruning")))).facts

    assert (kept.value, kept.doubts) == (Skill(name="GRAFTING"), ())
    assert other.value == Skill(name="Pruning")


ONE_HEADING = "\n".join(
    ("Orchard Works, Pune", "Head Gardener", "2020 - 2022", "Gardener", "2018 - 2020")
)


def quotes_of(resume: CheckedResume) -> list[str]:
    return [proposal.evidence for proposal in resume_proposals(resume).facts]


def test_a_job_below_the_employers_line_keeps_that_line_with_its_own() -> None:
    resume = check(
        ONE_HEADING,
        experience=[
            entry(2, 3, 1, employer="Orchard Works", title="Head Gardener", dates="2020 - 2022"),
            entry(4, 5, 1, employer="Orchard Works", title="Gardener", dates="2018 - 2020"),
        ],
    )

    assert quotes_of(resume) == [
        "Orchard Works, Pune\nHead Gardener\n2020 - 2022",
        "Orchard Works, Pune\nGardener\n2018 - 2020",
    ]


def test_a_job_that_names_the_employer_in_its_own_lines_is_quoted_once() -> None:
    resume = check(
        "Gardener at Orchard Works\n2019 - 2022",
        experience=[entry(1, 2, 1, employer="Orchard Works", title="Gardener")],
    )

    assert quotes_of(resume) == ["Gardener at Orchard Works\n2019 - 2022"]


def test_an_employer_without_a_position_is_quoted_as_the_resume_names_it() -> None:
    assert quotes_of(checked(experience=(employment("Orchard Works"),))) == ["Orchard Works"]


def test_a_long_job_is_cut_to_make_room_for_its_employer_and_never_the_employer() -> None:
    long = "g" * EVIDENCE_MAX_LENGTH
    quote_of_the_job = Evidence(text=long, start=100, end=100 + EVIDENCE_MAX_LENGTH)
    job = position().model_copy(update={"evidence": quote_of_the_job})

    heading = employment("Orchard Works", job).model_copy(
        update={"evidence": quote("Orchard Works")}
    )

    [quoted] = quotes_of(checked(experience=(heading,)))

    assert quoted == f"Orchard Works\n{long}"[:EVIDENCE_MAX_LENGTH]


def test_a_resume_that_ends_a_job_before_it_starts_keeps_the_job_and_counts_the_dates() -> None:
    resume = check(
        "Gardener at Orchard Works\n2022 - 2019",
        experience=[
            entry(1, 2, 1, employer="Orchard Works", title="Gardener", dates="2022 - 2019")
        ],
    )

    [proposal] = resume_proposals(resume).facts

    assert proposal.value == Job(employer="Orchard Works", title="Gardener")
    assert Doubt.DATE_NOT_READ in proposal.doubts
    assert DroppedFact(part=FactPart.DATES, reason=DropReason.DATES_OUT_OF_ORDER) in resume.dropped


def test_dates_that_cannot_both_be_true_are_left_out_and_counted() -> None:
    earlier, later = PartialDate(year=2019, month=None), PartialDate(year=2022, month=None)
    backwards = position().model_copy(update={"start": later, "end": earlier})
    ended = position("Picker").model_copy(update={"start": earlier, "end": later, "current": True})
    course = study().model_copy(update={"start": later})

    proposals = resume_proposals(
        checked(experience=(employment(None, backwards, ended),), education=(course,))
    )

    assert [proposal.value for proposal in proposals.facts] == [
        Job(title="Gardener"),
        Job(title="Picker", start=earlier),
        Education(institution="Hillside College"),
    ]
    assert [(drop.part, drop.reason) for drop in proposals.dropped] == [
        (FactPart.DATES, DropReason.DATES_OUT_OF_ORDER),
        (FactPart.DATES, DropReason.DOES_NOT_FIT_THE_PROFILE),
        (FactPart.DATES, DropReason.DATES_OUT_OF_ORDER),
    ]


@pytest.mark.parametrize("model", [Job, Education])
@pytest.mark.parametrize(
    ("start", "end"),
    [((2022, None), (2019, None)), ((2022, 6), (2022, 5))],
)
def test_a_job_or_a_course_cannot_end_before_it_starts(
    model: type[Job | Education],
    start: tuple[int, int | None],
    end: tuple[int, int | None],
) -> None:
    named_by = "title" if model is Job else "degree"
    period = {
        "start": PartialDate(year=start[0], month=start[1]),
        "end": PartialDate(year=end[0], month=end[1]),
    }

    with pytest.raises(ValidationError, match="ends before it starts"):
        model.model_validate({named_by: "Gardener", **period})


def test_a_current_job_has_not_ended() -> None:
    year = PartialDate(year=2022, month=None)

    with pytest.raises(ValidationError, match="is current and has ended"):
        Job(title="Gardener", current=True, end=year)
    assert Job(title="Gardener", start=year, end=PartialDate(year=2022, month=3))


def test_two_jobs_that_read_alike_are_both_offered() -> None:
    once = employment("Orchard Works", position())

    assert len(values(checked(experience=(once, employment(None, position("Picker")), once)))) == 3


def test_figures_and_icon_font_marks_do_not_cost_a_fact() -> None:
    resume = checked(
        experience=(employment("84.51\u00b0", position("\uf007 Analyst")),),
        education=(study(result="3.8/4.0"),),
    )

    job, course = values(resume)

    assert job == Job(employer="84.51\u00b0", title="Analyst")
    assert isinstance(course, Education)
    assert course.result == "3.8/4.0"


@pytest.mark.parametrize(
    ("written", "stored"),
    [
        ("linkedin.com/in/asha", "https://linkedin.com/in/asha"),
        ("www.example.org", "https://www.example.org"),
        ("HTTP://example.org/a%20b", "HTTP://example.org/a%20b"),
        ("https://example.org/?q=1#top", "https://example.org/?q=1#top"),
    ],
)
def test_a_link_is_stored_as_an_address_that_opens(written: str, stored: str) -> None:
    assert values(checked(links=(link(written),))) == [Link(link_kind="other", url=stored)]


@pytest.mark.parametrize(
    "address",
    [
        "javascript:alert(1)",
        "mailto:asha@example.com",
        "ftp://example.com/cv",
        "https://asha@example.com",
        "data:text/html,x",
        "https://localhost",
        "https://.",
        "https://..",
        "https://a..b",
        "exa mple.com",
        "https://[half",
    ],
)
def test_what_is_no_web_address_is_left_out_and_counted(address: str) -> None:
    proposals = resume_proposals(checked(links=(link(address),), skills=(skill("Pruning"),)))

    assert [proposal.value for proposal in proposals.facts] == [Skill(name="Pruning")]
    assert proposals.dropped == (
        DroppedFact(part=FactPart.LINK, reason=DropReason.DOES_NOT_FIT_THE_PROFILE),
    )


def test_only_what_does_not_fit_is_left_out_of_a_job_or_a_course() -> None:
    long = "a" * (NAME_MAX_LENGTH + 1)
    resume = checked(
        experience=(
            employment(
                long,
                position(
                    "Gardener",
                    location="b" * (SHORT_NAME_MAX_LENGTH + 1),
                    highlights=("Grew pears", "c" * (HIGHLIGHT_MAX_LENGTH + 1), "Led a team"),
                ),
                may_include_place=True,
            ),
        ),
        education=(study(degree="B.Sc", field=long, result="\u2022"),),
    )

    proposals = resume_proposals(resume)
    job, course = proposals.facts

    assert job.value == Job(title="Gardener", highlights=("Grew pears", "Led a team"))
    assert job.doubts == ()
    assert course.value == Education(
        institution="Hillside College", degree="B.Sc", end=PartialDate(year=2015, month=6)
    )
    assert refused(proposals) == [
        FactPart.EMPLOYER,
        FactPart.JOB_LOCATION,
        FactPart.HIGHLIGHT,
        FactPart.FIELD,
        FactPart.RESULT,
    ]


def test_a_fact_that_nothing_names_or_shows_is_left_out_and_counted() -> None:
    long = "a" * (NAME_MAX_LENGTH + 1)
    resume = checked(
        experience=(employment(long, position(None)),),
        education=(study(long),),
        skills=(skill("***"), skill("s" * (SHORT_NAME_MAX_LENGTH + 1))),
        certifications=(named(long),),
        languages=(named("\x00"),),
    )

    proposals = resume_proposals(resume)

    assert proposals.facts == ()
    assert refused(proposals) == [
        FactPart.EMPLOYER,
        FactPart.POSITION,
        FactPart.INSTITUTION,
        FactPart.EDUCATION,
        FactPart.SKILL,
        FactPart.SKILL,
        FactPart.CERTIFICATION,
        FactPart.LANGUAGE,
    ]


def test_private_values_do_not_show_in_a_repr() -> None:
    resume = checked(
        experience=(employment("Secretive", position("Secretive", highlights=("Secretive",))),),
        education=(study("Secretive"),),
        skills=(skill("Secretive"),),
        links=(link("secretive.example.com"),),
    )

    assert "ecretive" not in repr(resume_proposals(resume))


@pytest.mark.parametrize(("model", "fields"), [(Job, "employer"), (Education, "institution")])
def test_a_job_or_a_course_needs_a_name(model: type[Job | Education], fields: str) -> None:
    with pytest.raises(ValidationError, match="needs an"):
        model()
    assert model.model_validate({fields: "Orchard"})


def test_a_confirmed_name_or_address_covers_every_spelling_of_it() -> None:
    offered = resume_proposals(
        checked(
            skills=(skill("Grafting"), skill("C#")),
            certifications=(named("First Aid"),),
            languages=(named("HINDI"),),
            achievements=(skill("BEST GARDENER"),),
            links=(link("example.com/Asha"),),
        )
    ).facts
    known = [
        confirmed(value)
        for value in (
            Skill(name="grafting"),
            Skill(name="C"),
            Certification(name="FIRST  AID"),
            Language(name="Hindi"),
            Achievement(name="Best  gardener"),
            Link(link_kind="portfolio", url="https://www.EXAMPLE.com/Asha/"),
        )
    ]

    assert [proposal.value for proposal in not_yet_confirmed(offered, known)] == [Skill(name="C#")]


def test_a_confirmed_job_or_course_covers_only_the_same_whole_value() -> None:
    resume = checked(
        experience=(employment("Orchard Works", position(highlights=("Grew pears",))),),
        education=(study(),),
    )
    offered = resume_proposals(resume).facts
    job, course = offered
    newer = confirmed(Job(employer="Orchard Works", title="Gardener"))

    assert not_yet_confirmed(offered, [confirmed(job.value), confirmed(course.value)]) == ()
    assert [proposal.value for proposal in not_yet_confirmed(offered, [newer])] == [
        job.value,
        course.value,
    ]


def test_a_course_whose_level_the_person_told_is_not_offered_again() -> None:
    offered = resume_proposals(checked(education=(study(),))).facts
    [course] = [one.value for one in offered if isinstance(one.value, Education)]
    told = course.model_copy(update={"level": "bachelor"})

    assert not_yet_confirmed(offered, [confirmed(told)]) == ()


def job_of(
    employer: str | None,
    title: str | None,
    start: int | None = None,
    end: int | None = None,
    **more: str | bool,
) -> Job:
    dated = {"start": year(start), "end": year(end)}
    return Job.model_validate({"employer": employer, "title": title, **dated, **more})


def course_of(
    institution: str | None, degree: str | None, field: str | None, end: int | None = None
) -> Education:
    return Education(institution=institution, degree=degree, field=field, end=year(end))


def year(number: int | None) -> PartialDate | None:
    return None if number is None else PartialDate(year=number, month=None)


@pytest.mark.parametrize(
    ("read", "settled", "alike"),
    [
        (
            job_of("Orchard Works", "Gardener", location="Pune"),
            job_of("ORCHARD  works", "gardener"),
            True,
        ),
        (job_of(None, "Gardener"), job_of("Orchard Works", "Gardener"), True),
        (job_of("Orchard Works", "Gardener"), job_of(None, "Gardener"), True),
        (job_of("Orchard Works", None), job_of("Orchard Works", "Gardener"), True),
        (job_of(None, "Gardener", location="Pune"), job_of(None, "Gardener"), True),
        (job_of("बाग", "माली", location="Pune"), job_of("बाग", "माली"), True),
        (job_of("बाग", "मालि"), job_of("बाग", "माली"), False),
        (job_of("Orchard Works", "Picker"), job_of("Orchard Works", "Gardener"), False),
        (job_of("Hillside", "Gardener"), job_of("Orchard Works", "Gardener"), False),
        (job_of("Orchard Works", None), job_of(None, "Gardener"), False),
        (course_of("Hillside", "BSc", "Botany"), course_of("hillside", "BSc", None), True),
        (course_of("Hillside", "BSc", "Botany"), course_of("Hillside", "BSc", "Zoology"), True),
        (course_of("Hillside", "BSc", "Botany"), course_of("Hillside", "MSc", "Botany"), True),
        (course_of("Hillside", "BSc", None), course_of(None, "BSc", None), True),
        (course_of("Hillside", None, None), course_of("Hillside", "BSc", "Botany"), True),
        (course_of("Hillside", "BSc", None), course_of("Hillside", None, "Botany"), True),
        (course_of("Hillside", "BSc", "Botany"), course_of("Hillside", "MSc", "Zoology"), False),
        (course_of("Hillside", "BSc", None), course_of("Valley", "BSc", None), False),
        (course_of("Hillside", None, None), course_of(None, "BSc", None), False),
        (course_of(None, "BSc", "Botany"), course_of(None, "MSc", "Zoology"), False),
        (
            job_of("Orchard Works", "Head Gardener (Roses)", 2019, 2022),
            job_of("Orchard Works", "Head Gardener", 2019, 2022),
            True,
        ),
        (
            job_of("Orchard Works, Pune", "Gardener", 2019, 2022),
            job_of("Orchard Works", "Gardener", 2019, 2022),
            True,
        ),
        (
            job_of("Orchard Works Pvt. Ltd.", "Gardener", 2019),
            job_of("Orchard Works Pvt Ltd", "Gardener", 2019),
            True,
        ),
        (
            job_of("Orchard Works", "Sr. Gardener", current=True, start=2019),
            job_of("Orchard Works", "Senior Gardener", current=True, start=2019),
            True,
        ),
        (
            job_of("Orchard Works", "Head Gardener", 2022),
            job_of("Orchard Works", "Gardener", 2019, 2022),
            False,
        ),
        (
            job_of("Orchard Works", "Head Gardener", 2019, current=True),
            job_of("Orchard Works", "Gardener", 2019),
            False,
        ),
        (
            job_of("Hillside", "Picker", 2019, 2022),
            job_of("Orchard Works", "Gardener", 2019, 2022),
            False,
        ),
        (
            course_of("Hillside", "BSc Botany", None, 2015),
            course_of("Hillside", "BSc", "Botany", 2015),
            True,
        ),
        (
            course_of("Hillside College, Pune", "BSc", "Botany", 2015),
            course_of("Hillside College", "BSc", "Botany", 2015),
            True,
        ),
        (
            course_of("Hillside", "MSc", "Zoology", 2017),
            course_of("Hillside", "BSc", "Botany", 2015),
            False,
        ),
        (course_of("Hillside", "BSc Botany", None), course_of("Hillside", "BSc", "Botany"), True),
        (course_of(None, "BSc Botany", None, 2015), course_of(None, "BSc", "Botany", 2015), True),
        (course_of(None, "BSc Botany", None), course_of("Hillside", "BSc", "Botany"), True),
        (
            course_of("Valley", "MSc", "Zoology", 2015),
            course_of("Hillside", "BSc", "Botany", 2015),
            False,
        ),
    ],
)
def test_a_job_or_a_course_that_may_be_a_confirmed_one_is_offered_with_a_doubt(
    read: Job | Education, settled: Job | Education, alike: bool
) -> None:
    offered = (ProposedFact(value=read, evidence="quote", doubts=(Doubt.SEVERAL_DATES,)),)
    doubt = Doubt.LIKE_A_CONFIRMED_JOB if isinstance(read, Job) else Doubt.LIKE_A_CONFIRMED_COURSE

    [kept] = not_yet_confirmed(offered, [confirmed(settled)])

    assert kept.value == read
    assert kept.doubts == ((Doubt.SEVERAL_DATES, doubt) if alike else (Doubt.SEVERAL_DATES,))


def test_what_a_fact_was_before_covers_and_resembles_like_its_value() -> None:
    read = job_of(None, "Gardener", location="Pune")
    corrected = confirmed(job_of("Orchard Works", "Head Gardener"), read)
    offered = tuple(
        ProposedFact(value=value, evidence="quote")
        for value in (read, job_of(None, "Gardener"), job_of("Orchard Works", "Head Gardener"))
    )

    [kept] = not_yet_confirmed(offered, [corrected, corrected])

    assert kept.value == job_of(None, "Gardener")
    assert kept.doubts == (Doubt.LIKE_A_CONFIRMED_JOB,)


def test_with_nothing_confirmed_the_same_title_at_the_same_employer_twice_has_no_doubt() -> None:
    twice = employment("Orchard Works", position(start=2018), position(start=2021))
    offered = resume_proposals(checked(experience=(twice,))).facts

    assert not_yet_confirmed(offered, []) == offered
    assert [proposal.doubts for proposal in offered] == [(), ()]


def test_a_job_keeps_the_points_that_fit_and_counts_the_rest() -> None:
    many = tuple(f"Point number {number}" for number in range(HIGHLIGHTS_MAX_COUNT + 3))
    long = tuple(f"{number} " + "a" * 1900 for number in range(22))

    proposals = resume_proposals(
        checked(
            experience=(
                employment("Orchard Works", position("Gardener", highlights=many)),
                employment("Hillside", position("Grower", highlights=(*long, "Short"))),
            )
        )
    )

    first, second = (proposed.value for proposed in proposals.facts)
    assert isinstance(first, Job)
    assert isinstance(second, Job)
    assert first.highlights == many[:HIGHLIGHTS_MAX_COUNT]
    assert second.highlights == (*long[:21], "Short")
    assert [drop.part for drop in proposals.dropped] == [FactPart.HIGHLIGHT] * 4


def test_of_the_values_a_fact_had_the_first_and_the_newest_are_remembered() -> None:
    had = [Skill(name=f"Skill {number}") for number in range(FORMER_VALUES_MAX + 3)]

    kept = values_to_remember([*had, had[-1]])

    assert kept == (had[0], *had[4:])
    assert len(kept) == FORMER_VALUES_MAX
