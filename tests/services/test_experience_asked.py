import signal
import time
from collections.abc import Iterator
from itertools import product
from types import FrameType

import pytest
from pydantic import ValidationError

from applywell.schemas.experience import ExperienceAsked, ExperienceDemand
from applywell.services.experience_asked import read_experience_asked
from tests.services.experience_samples import NONE_STATED, SAMPLES, UNCLEAR

type Reading = float | str


def _reading(asked: ExperienceAsked) -> Reading:
    return asked.deciding.minimum_years if asked.deciding else asked.state


def _shown(asked: ExperienceAsked) -> str:
    return " ".join(
        "-".join(
            f"{years:g}"
            for years in (demand.minimum_years, demand.maximum_years)
            if years is not None
        )
        + demand.requirement[0]
        for demand in asked.demands
    )


@pytest.mark.parametrize(("text", "demands", "decides"), SAMPLES)
def test_a_passage_is_read_as_a_person_would_read_it(
    text: str, demands: str, decides: Reading
) -> None:
    asked = read_experience_asked("Team member", text)

    assert _shown(asked) == demands
    assert _reading(asked) == decides
    assert asked.state == ("decided" if isinstance(decides, int | float) else decides)


@pytest.mark.parametrize("text", [sample[0] for sample in SAMPLES])
def test_the_evidence_is_a_short_passage_of_the_post(text: str) -> None:
    for demand in read_experience_asked("Team member", text).demands:
        assert demand.evidence in text
        assert any(character.isalnum() for character in demand.evidence)


def test_a_long_sentence_is_cut_between_words_and_keeps_the_figure() -> None:
    opening = "The person we want " + "keeps careful records and " * 20
    text = f"{opening}has at least 4 years of experience " + "while staying calm and " * 20

    [demand] = read_experience_asked("Clerk", text).demands

    assert demand.evidence in text
    assert "at least 4 years of experience" in demand.evidence
    assert len(demand.evidence) <= 200
    assert f" {demand.evidence} " in f" {text} "


@pytest.mark.parametrize(
    ("text", "subject"),
    [
        ("3+ years of Python experience", "Python"),
        ("5 years of relevant professional experience", None),
        ("2 years of experience in retail banking.", "retail banking"),
        ("You have 4+ years building data pipelines, ideally.", "building data pipelines"),
        ("3+ years with Kubernetes", "Kubernetes"),
        ("6+ years of hands-on B2B SaaS sales experience", "B2B SaaS sales"),
        ("5+ years of experience", None),
    ],
)
def test_what_the_years_are_of_is_kept_when_the_post_says(text: str, subject: str | None) -> None:
    [demand] = read_experience_asked("Team member", f"Requirements\n- {text}").demands

    assert demand.subject == subject


@pytest.mark.parametrize(
    ("title", "demands", "decides"),
    [
        ("Sales Executive (2-5 years)", "2-5r", 2),
        ("Staff Nurse - 3+ Yrs Exp", "3r", 3),
        ("Driver (Freshers)", "0r", 0),
        ("Senior Accountant", "", NONE_STATED),
        ("10 Year Anniversary Sale Assistant", "", UNCLEAR),
        ("Project Lead, 2 year contract", "", UNCLEAR),
    ],
)
def test_the_title_is_read_too(title: str, demands: str, decides: Reading) -> None:
    asked = read_experience_asked(title, "")

    assert _shown(asked) == demands
    assert _reading(asked) == decides
    assert all(demand.evidence in title for demand in asked.demands)


def test_different_ways_to_meet_a_demand_carry_one_group_number() -> None:
    text = (
        "Requirements\n- 8 years of experience in nursing\n"
        "- A degree and 4 years of management, or a diploma and 6 years of management"
    )

    asked = read_experience_asked("Matron", text)

    assert [demand.alternative_group for demand in asked.demands] == [None, 1, 1]
    assert asked.deciding == asked.demands[0]


def test_a_post_that_speaks_of_years_beyond_reason_is_not_read() -> None:
    asked = read_experience_asked("Clerk", "5 years of experience. " * 201)

    assert asked.demands == ()
    assert asked.state == "unclear"
    assert asked.unread_sentences[0] == "5 years of experience."


_HOSTILE_LIMIT_SECONDS = 20


class _TooSlow(Exception):
    pass


def _give_up(signal_number: int, frame: FrameType | None) -> None:
    raise _TooSlow


@pytest.fixture
def cpu_limit() -> Iterator[None]:
    before = signal.signal(signal.SIGVTALRM, _give_up)
    signal.setitimer(signal.ITIMER_VIRTUAL, _HOSTILE_LIMIT_SECONDS)
    yield
    signal.setitimer(signal.ITIMER_VIRTUAL, 0)
    signal.signal(signal.SIGVTALRM, before)


def _cpu_seconds(text: str) -> float:
    started = time.process_time()
    read_experience_asked("Clerk", text)
    return time.process_time() - started


@pytest.mark.parametrize(
    ("head", "unit", "tail"),
    [
        ("", "5 years of experience ", ""),
        ("", "years ", ""),
        ("", "a, " * 70 + "years ", "(" * 200),
        ("", "3 years" + " " * 4900, ""),
        ("", "no " * 80 + "3 years of experience; ", ""),
        ("", "x\n", "3 years of experience"),
        ("", "- ", "3 years"),
        ("", "no " * 100 + "freshers ", ""),
        ("", "1", " years of experience"),
        ("3", " ", "years"),
        ("3 years for", " \n", ""),
    ],
)
@pytest.mark.usefixtures("cpu_limit")
def test_the_work_grows_with_the_length_of_a_hostile_post_and_no_faster(
    head: str, unit: str, tail: str
) -> None:
    short = max(100_000 // len(unit), 1)
    fastest = [
        min(_cpu_seconds(head + unit * count + tail) for _ in range(3))
        for count in (short, short * 4)
    ]

    assert fastest[1] < 9 * fastest[0] + 0.05


def test_a_demand_cannot_run_downwards() -> None:
    with pytest.raises(ValidationError):
        ExperienceDemand(
            minimum_years=5,
            maximum_years=3,
            requirement="required",
            subject=None,
            evidence="5-3 years",
            alternative_group=None,
        )


def test_a_preferred_demand_cannot_decide() -> None:
    preferred = ExperienceDemand(
        minimum_years=5,
        maximum_years=None,
        requirement="preferred",
        subject=None,
        evidence="5 years preferred",
        alternative_group=None,
    )

    with pytest.raises(ValidationError):
        ExperienceAsked(demands=(preferred,), deciding=preferred, unread_sentences=())
    with pytest.raises(ValidationError):
        ExperienceAsked(demands=(), deciding=preferred, unread_sentences=())


def test_an_unread_mention_is_kept_in_the_words_of_the_post() -> None:
    text = "Requirements\n- You worked at sea for 7 years\n- A clean licence"

    asked = read_experience_asked("Driver", text)

    assert asked.demands == ()
    assert asked.unread_sentences == ("You worked at sea for 7 years",)


def test_a_decided_post_still_carries_what_was_not_read() -> None:
    text = "Requirements\n- 3 years of welding experience\n- You worked at sea for 2 years"

    asked = read_experience_asked("Welder", text)

    assert asked.state == "decided"
    assert asked.unread_sentences == ("You worked at sea for 2 years",)


_OPENERS = (
    "",
    "We are hiring someone with ",
    "Our client requires ",
    "About us\nA shop.\n\n",
    "Benefits\n- ",
    "Candidates bring ",
    "Not more than ",
    "Our team has ",
)
_PLURAL_COUNTS = ("5", "5+", "5-plus", "several", "a few", "2 1/2", "3/5", "3-6", "twenty", "99")
_PLURAL_UNITS = ("years", "yrs", "months", "decades", "yearsof", "years'")
_SINGULAR_COUNTS = ("a", "one", "\u00bd", "a full")
_SINGULAR_UNITS = ("year", "month", "decade")
_TAILS = (
    "",
    " of experience.",
    " in a bakery.",
    " running kilns.",
    " or a degree.",
    " of education or childcare experience",
    " behind the wheel",
)


def test_no_length_of_time_is_ever_dropped_without_proof() -> None:
    lengths = (
        *product(_PLURAL_COUNTS, _PLURAL_UNITS),
        *product(_SINGULAR_COUNTS, _SINGULAR_UNITS),
    )
    dropped = [
        text
        for opener, (count, unit), tail in product(_OPENERS, lengths, _TAILS)
        if not _is_kept(text := f"{opener}{count} {unit}{tail}")
    ]

    assert dropped == []


def _is_kept(text: str) -> bool:
    asked = read_experience_asked("Team member", text)
    return bool(asked.demands or asked.unread_sentences)


@pytest.mark.parametrize(
    ("proven", "lookalike"),
    [
        (
            "We have looked after gardens for over 30 years.",
            "We have openings for 4 years experienced welders.",
        ),
        ("We have 20 years behind us.", "We have 5 years as the minimum for pharmacists."),
        ("Our 25 years of baking speak for themselves.", "Our 5 years minimum binds drivers."),
        ("For over 40 years, we have cut glass.", "For over 4 years you have driven lorries."),
        ("The studio opened 6 years ago.", "3 years agricultural experience."),
        ("Most of our pupils are 11 years old.", "5 years of old-building repair experience."),
        ("Age limit: 35 years.", "Aged care: 2 years of experience."),
        ("We offer a 12 month contract.", "We need a 3 year record of experience in kennels."),
    ],
)
def test_only_proof_beside_the_figure_leaves_a_length_of_time_out(
    proven: str, lookalike: str
) -> None:
    assert not _is_kept(proven)
    assert _is_kept(lookalike)


_HIRING = (
    ("We are hiring a nurse with 5 years of experience.", 5),
    ("We expect 5 years of experience.", 5),
    ("We are looking for someone with several years of experience in care.", UNCLEAR),
    ("Our client requires a decade of experience.", UNCLEAR),
    ("We are looking for an editor with 5-plus years of newsroom experience.", 5),
    ("About us\nA hospital.\n\nNurse, 4 years of experience.", UNCLEAR),
    ("Freshers are strictly avoided.", UNCLEAR),
)

_REQUIRED = (
    ("Several years managing teams", UNCLEAR),
    ("\u00bd year of experience", UNCLEAR),
    ("2 1/2 years of experience", UNCLEAR),
    ("10+ yearsof technical experience", 10),
    ("3 years of education or childcare experience", 3),
    ("5 years of contract or procurement management", UNCLEAR),
    ("3+ years of course or curriculum development", 3),
    ("6 months to 2 years of sales experience", 0.5),
    ("1 year to 3 years of experience", 1),
    ("Between 1 year and 3 years of experience", 1),
    ("3~5 years of experience", 3),
    ("3.5 years to 8 years of experience is required", 3.5),
    ("Registered nurse for at least 2 years", UNCLEAR),
    ("Contract negotiation for 5+ years", UNCLEAR),
    ("16-20 years", UNCLEAR),
    ("Diploma + 5 yrs / Degree + 3 yrs experience", 3),
    ("Degree with 3 years experience / Diploma with 6 years experience", 3),
    ("5+ years of experience with a BS degree, 2+ years of experience with PhD", 2),
    (
        "Bachelor's: 5 years of experience\n- Master's: 3 years of experience\n"
        "- PhD: 0 years of experience",
        0,
    ),
    ("4 years of experience. In lieu of a degree, 8 years of experience.", 4),
    ("A bachelor's degree or 4+ years", UNCLEAR),
    ("4+ years or a degree", UNCLEAR),
    ("6 months of driving experience required, or graduate of a driving school.", UNCLEAR),
    ("5+ years in product, including tools or at least one year in an engineering role", 5),
    ("No more than 5 years", UNCLEAR),
    ("At most 3 years", UNCLEAR),
    ("5 years of experience maximum", UNCLEAR),
    ("You don't need 10 years of experience.", UNCLEAR),
    ("We don't require 5 years of experience.", UNCLEAR),
    ("5 years of experience is an asset", NONE_STATED),
    ("5 years of experience would be great", NONE_STATED),
    ("5 years of experience (ideal)", NONE_STATED),
    (
        "Welder I: 1 year of experience\n- Welder II: 3 years of experience\n"
        "- Welder III: 6 years of experience",
        1,
    ),
    ("RN I: 0-1 years of experience\n- RN II: 2+ years of experience", 0),
    ("Level 1 - 1 year experience\n- Level 2 - 4 years experience", 1),
    ("For RN I, 1 year of experience. For RN II, 4 years of experience.", 1),
    ("5 years (3 minimum) experience", UNCLEAR),
    ("Excavator: 3 years (Required)", 3),
    ("Dental: 1 year (Preferred)", NONE_STATED),
    ("4 years of experience.\n- RN III: several years", UNCLEAR),
    ("4 years of experience.\n- We plan for 12 months.", 4),
)


@pytest.mark.parametrize(
    ("text", "decides"),
    [*_HIRING, *((f"Requirements\n- {text}", decides) for text, decides in _REQUIRED)],
)
def test_wording_that_was_once_misread(text: str, decides: Reading) -> None:
    assert _reading(read_experience_asked("Team member", text)) == decides


_BESIDE_A_HIGHER_FIGURE = (
    ("20+ years in mining, including 10+ years of experience as a foreman", UNCLEAR),
    ("Diploma with 6 years experience, Associate's with 4 years, Bachelor's with 2 years", UNCLEAR),
    ("4 years of experience in tiling\n- A decade on building sites", UNCLEAR),
    ("8+ years of audit experience and 12+ total tax experience", UNCLEAR),
    ("5+ years of experience as a Master's holder, 3+ as a PhD holder", UNCLEAR),
    ("4+ years of experience in data work (or 2+ with a PhD)", UNCLEAR),
    ("15+ overall years of experience, 5+ years of it in claims", 15),
    ("8+ years of welding experience (11+ without a degree)", 8),
    (
        "A bachelor's degree with 10+ years of experience or a master's degree with 8+ years "
        "or a PhD with 5+ years of experience preferred.",
        UNCLEAR,
    ),
    ("8+ years of combined experience in roofing and cladding\n- 2 years of crew leading", 8),
    ("10 or more years of experience in nursing, with at least 5 years on wards", 10),
    ("20+ years experience in freight\n- 10+ years leading depots", UNCLEAR),
    ("No fewer than 6 years of baking experience; 2+ years of managing experience", 6),
    ("8+ years of experience in audit, not tax\n- 2+ years of payroll experience", UNCLEAR),
    ("9+ years of experience in lieu of a degree\n- A degree and 5+ years of experience", 5),
    ("A diploma and 4+ years of experience (or 6+ years of equivalent experience)", 4),
    (
        "4 years of surveying experience\n"
        + "- Keeps tidy field notes and careful records\n" * 6
        + "- A degree in civil engineering, geography, mathematics, surveying "
        "or related fields (or 5+ yrs. of equivalent experience)",
        4,
    ),
    (
        "2+ years of payroll experience\n- Not tax work, but 8+ years of experience in audit",
        UNCLEAR,
    ),
    (
        "8 years of rigging experience\n\nNote\nAlternatively, 3 years of experience at sea.",
        UNCLEAR,
    ),
)

_BESIDE_AN_UNRELATED_LENGTH = (
    "We will bake here for years to come.",
    "Time off includes a year-end week of rest.",
    "Kilns can take months or years to build.",
    "Pay depends on relevant years of experience and training.",
    "A sabbatical for employees with 5+ years of service.",
    "We plan the next 10 years of growth.",
    "Voted a top workplace for 7 years in a row.",
)

_FOR_A_LEVEL = (
    "3+ years of clinic experience (7+ years for Sr.)",
    "6+ years of survey experience (8+ years for the Principal level).",
    "3+ years of catering experience; 5+ for sr.",
)

_NOT_A_DEMAND = (
    "Available for a minimum three-month assignment",
    "Turn findings into clear 6-12+ month plans",
    "A 3-month draw while you settle in",
    "Comfortable with long sales cycles (1-3 months)",
    "Keeps a near-term focus (2-4 years)",
    "12 months+ of articleship remaining",
    "Field visitor - 6 months contractual",
    "You do not need experience in all three.",
    "You will gain 2 years of experience",
)


@pytest.mark.parametrize(("text", "decides"), _BESIDE_A_HIGHER_FIGURE)
def test_a_higher_figure_in_doubt_takes_the_decision_away(text: str, decides: Reading) -> None:
    asked = read_experience_asked("Team member", f"Requirements\n- {text}")

    assert _reading(asked) == decides


@pytest.mark.parametrize("unrelated", _BESIDE_AN_UNRELATED_LENGTH)
def test_an_unrelated_length_takes_no_decision_away(unrelated: str) -> None:
    text = f"Requirements\n- 4 years of bakery experience\n\nAbout the job\n{unrelated}"

    assert _reading(read_experience_asked("Baker", text)) == 4


@pytest.mark.parametrize("text", _FOR_A_LEVEL)
def test_a_figure_for_another_level_leaves_the_post_unclear(text: str) -> None:
    assert read_experience_asked("Cook", f"Requirements\n- {text}").state == "unclear"


@pytest.mark.parametrize("text", _NOT_A_DEMAND)
def test_a_length_tied_to_something_else_decides_nothing(text: str) -> None:
    assert read_experience_asked("Team member", f"Requirements\n- {text}").deciding is None


@pytest.mark.parametrize(
    ("text", "decides"),
    [
        ("6+ years of sales experience, ideally closing big accounts; 2+ years of coaching", 6),
        ("At least 10 years of experience in digital-asset custody or trust", 10),
        ("5 years of benefits administration experience", 5),
        ("3 years of access management experience", 3),
        ("8 years of experience or the equivalent, culminating in 9 years in all", UNCLEAR),
    ],
)
def test_a_word_of_the_trade_is_not_read_as_doubt(text: str, decides: Reading) -> None:
    asked = read_experience_asked("Team member", f"Required qualifications\n- {text}")

    assert _reading(asked) == decides


def test_a_heading_that_tells_what_is_given_asks_for_nothing() -> None:
    text = "What you get when you need experience with us\n- 2 years of experience with mentors"

    assert read_experience_asked("Trainee", text).deciding is None


def test_a_subject_stops_before_the_next_demand() -> None:
    text = "Requirements\n- 10+ years experience including 5 years as Vice Principal"

    whole, part = read_experience_asked("Principal", text).demands

    assert (whole.subject, part.subject) == (None, "Vice Principal")


_PREFERENCE_ABOUT_SOMETHING_ELSE = (
    "4 years of midwifery experience required and second language preferred",
    "Own van preferred and 2 years of plumbing experience required",
    "B.Ed preferred with 3 years of teaching experience",
    "6 years in payroll with SAP preferred",
    "4 years of experience in events, hospitality or retail, highly preferred.",
    "3 years as a ward lead (preferred), sister or staff nurse",
    "4 years of tax experience - audit experience preferred",
    "Must have 3 years of lorry driving experience and forklift ticket a plus.",
    "Joining bonus for welders with 2 years of experience.",
    "7 years of bonus scheme design experience",
    "5 years as a preferred vendor coordinator",
    "Preferred: 6 years of experience; Required: 4 years of experience",
)

_YEARS_ADDED_TO_A_DEGREE = (
    "A nursing diploma, plus 3 years of ward experience.",
    "B.Com degree or equivalent, plus two (2) years of experience in accounts.",
    "Trade certificate plus 4-6 years of fitting experience",
)

_NOT_A_PREFERRED_HEADING = (
    "Requirements\nGNM preferred\nMinimum 2 years of ward experience",
    "Qualifications\nDiploma preferred\n3 years of wiring experience required",
    "Requirements\nLocal drivers preferred\n4 years of driving experience",
    "Joining bonus available\n2 years of teaching experience required",
    "Preferred shift: Days\nMinimum 1 year of kitchen experience",
    "Preferred location: Nashik\nRequires 3 years of experience",
    "Good to have: Busy\nExp: 2-4 yrs",
    "Nice to have\n- Excel\n\nMinimum 4 years of experience is required.",
    "Required and Preferred Qualifications\n- 3 years of experience",
    "Preferred Qualifications\n- Spanish\n- 2 years of experience required",
)

_UNDER_A_PREFERRED_HEADING = (
    "Preferred qualifications:\n- 5+ years supporting surgical teams",
    "Bonus points\n- 3 years of rigging experience",
    "These qualifications would be nice to have:\n- 4 years of kiln experience",
    "What makes you stand out\n- 2 years of tutoring experience",
    "Ideally 6 years of experience in freight",
    "2 years in a clinic would be a bonus",
    "3 years of depot experience is preferred but not required.",
)

_HIGHER_AND_UNPROVEN = (
    "A decade of experience in haulage",
    "twenty-five years of nursing experience",
    "9 1/2 years of teaching experience",
    "Registered electrician for at least 9 years",
    "You worked as a cook for 9 years",
    "Have been driving coaches for over 9 years",
)

_NOT_SAID_TO_BE_WORK = (
    "3 years clean licence record",
    "Full licence, at least 2 years",
    "Minimum 2 years of college",
    "10+2 years",
    "Look after children of 4 to 9 years",
    "Experience with infants ages 1 - 2 years",
    "Sign up for 2 years",
    "At least 2 years validity on visa",
)

_A_CHOICE_OF_WAYS = (
    "ANM + 2 years or GNM + 5 years",
    "ITI with 6 years experience / B.Tech with 1 year experience",
    "NVQ with 4 years or HND with 2 years of joinery experience",
    "Trainee: 1 year of experience\n- Chargehand: 4 years of experience",
    "Junior Tutor (1-2 years of experience)\n- Lead Tutor (5-7 years of experience)",
)

_NOT_PROOF_OF_SOMETHING_ELSE = (
    "Our 4 years of experience requirement is strict.",
    "We have shifts for people who have driven for 4 years.",
    "a 3 year lease management background",
    "Hartwood Care has 9 years of experience in home nursing.",
)

_PLAIN_FORMS = (
    ("Professional experience, typically 7+ years, in a kitchen", 7),
    ("4 years of experience in tills\n- Degree from a 4 year accredited university", 4),
    (
        "Selling craft: 6 years of counter sales experience with a sound grasp of stock rotation\n"
        "- Trade knowledge: 2 years of experience selling paint to builders and decorators",
        6,
    ),
    ("3+ years in retail banking", 3),
    ("5 years of staff nursing", 5),
    ("2+ years as a site electrician", 2),
    ("4+ years teaching primary classes", 4),
    ("Experience:\n2-4 years", 2),
    ("Excavator operating: 3 years (Required)", 3),
)


@pytest.mark.parametrize("text", _PREFERENCE_ABOUT_SOMETHING_ELSE)
def test_a_wish_for_something_else_never_drops_the_years(text: str) -> None:
    asked = read_experience_asked("Team member", f"Requirements\n- {text}")

    assert asked.state != "none_stated"


@pytest.mark.parametrize("text", _NOT_A_PREFERRED_HEADING)
def test_a_line_about_one_thing_heads_no_preferred_section(text: str) -> None:
    assert read_experience_asked("Team member", text).state != "none_stated"


@pytest.mark.parametrize("text", _UNDER_A_PREFERRED_HEADING)
def test_years_that_are_plainly_wished_for_ask_nothing(text: str) -> None:
    post = f"You must hold a valid permit.\n\n{text}"

    assert read_experience_asked("Team member", post).state == "none_stated"


@pytest.mark.parametrize(
    ("insisting", "other"),
    list(
        product(
            ("required", "is a must", "minimum", "is mandatory"),
            ("Tamil preferred", "own tools a plus", "sign-on bonus", "a CPR card desirable"),
        )
    ),
)
def test_an_insisting_word_beside_a_wish_is_never_read_as_nothing(
    insisting: str, other: str
) -> None:
    for text in (
        f"3 years of experience {insisting} and {other}",
        f"{other} and 3 years of experience {insisting}",
        f"{other}; 3 years of experience {insisting}",
        f"Nice to have\n- 3 years of experience {insisting}, {other}",
    ):
        assert read_experience_asked("Cook", f"Requirements\n- {text}").state != "none_stated"


@pytest.mark.parametrize("higher", _HIGHER_AND_UNPROVEN)
def test_a_higher_figure_that_is_not_proven_leaves_no_lower_one_deciding(higher: str) -> None:
    text = f"Requirements\n- 2 years of experience in stores\n- {higher}"

    assert read_experience_asked("Team member", text).state == "unclear"


@pytest.mark.parametrize(
    ("count", "unit", "tail"),
    list(
        product(
            ("9", "9+", "nine", "8-10"),
            ("years", "yrs"),
            (" of experience", " of plastering", " in a school", "", " on the road"),
        )
    ),
)
def test_no_way_of_writing_a_higher_figure_leaves_a_lower_one_deciding(
    count: str, unit: str, tail: str
) -> None:
    text = f"Requirements\n- 2 years of experience in stores\n- {count} {unit}{tail}"

    deciding = read_experience_asked("Team member", text).deciding

    assert deciding is None or deciding.minimum_years > 2


@pytest.mark.parametrize("text", _NOT_SAID_TO_BE_WORK)
def test_years_that_nothing_calls_work_decide_nothing(text: str) -> None:
    assert read_experience_asked("Team member", f"Requirements\n- {text}").deciding is None


@pytest.mark.parametrize("text", _A_CHOICE_OF_WAYS)
def test_figures_that_may_be_a_choice_never_decide_the_higher_one(text: str) -> None:
    deciding = read_experience_asked("Team member", f"Requirements\n- {text}").deciding

    assert deciding is None or deciding.minimum_years <= 2


@pytest.mark.parametrize("text", _NOT_PROOF_OF_SOMETHING_ELSE)
def test_a_length_that_is_not_proven_something_else_is_not_left_out(text: str) -> None:
    assert read_experience_asked("Team member", f"Requirements\n- {text}").state == "unclear"


@pytest.mark.parametrize(("text", "decides"), _PLAIN_FORMS)
def test_a_plain_demand_for_experience_still_decides(text: str, decides: Reading) -> None:
    text = f"Requirements\n- {text}"

    assert _reading(read_experience_asked("Team member", text)) == decides


def test_a_degree_beside_one_figure_makes_no_way_of_the_other() -> None:
    text = "8 years of plant experience and 3 years of line experience, ideally holding a diploma"

    asked = read_experience_asked("Fitter", f"Requirements\n- {text}")

    assert [demand.alternative_group for demand in asked.demands] == [None, None]


_TIMES_SOMETHING_ELSE = (
    "Stay 3 years then gain wide experience",
    "1 year college experience",
    "Grasp the expansion roadmap (3 years in view)",
    "Available on a contract of 2 years in Muscat",
    "Experience of 3 year audit cycles",
)


@pytest.mark.parametrize("text", _TIMES_SOMETHING_ELSE)
def test_years_that_time_something_else_decide_nothing(text: str) -> None:
    assert read_experience_asked("Rigger", f"Requirements\n- {text}").deciding is None


@pytest.mark.parametrize(
    "beside", ["Help deliver a nine-year vision", "Sabbatical leave (over 9 years)"]
)
def test_a_higher_figure_proven_to_time_something_else_takes_nothing_away(beside: str) -> None:
    text = f"Requirements\n- 2 years of tax experience\n- {beside}"

    assert _reading(read_experience_asked("Clerk", text)) == 2


@pytest.mark.parametrize("text", _YEARS_ADDED_TO_A_DEGREE)
def test_years_added_with_plus_are_not_a_wish(text: str) -> None:
    asked = read_experience_asked("Team member", f"Requirements\n- {text}")

    assert asked.state == "decided"


@pytest.mark.parametrize(
    "text",
    [
        "4 years of experience in events, hospitality or retail, highly preferred.",
        "2 years of experience on a ward, a clinic or a care home, strongly preferred",
    ],
)
def test_a_wish_left_standing_alone_puts_the_years_in_doubt(text: str) -> None:
    assert read_experience_asked("Host", f"Requirements\n- {text}").state == "unclear"


def test_years_held_with_a_degree_are_one_way_to_meet_the_demand() -> None:
    text = "6 years of experience in dosing.\n- Open to a Bachelor's with 2 years"

    assert read_experience_asked("Chemist", f"Requirements\n- {text}").state == "unclear"


@pytest.mark.parametrize(
    "heading",
    [
        "Desired Qualifications:",
        "Desired experience:",
        "Desired:",
        "Desired Skills and Experience",
        "DESIRABLE CANDIDATES",
        "Desirable criteria",
        "Preferred Candidates",
    ],
)
def test_years_under_a_heading_that_may_name_what_is_asked_are_in_doubt(heading: str) -> None:
    text = f"Requirements\n- A clean licence\n\n{heading}\n- 3 years of experience driving vans"

    assert read_experience_asked("Driver", text).state == "unclear"


@pytest.mark.parametrize(
    "text", ["Desired: 3 years of experience", "Desirable - 3 years of experience"]
)
def test_a_line_labelled_as_desired_is_in_doubt(text: str) -> None:
    assert read_experience_asked("Nurse", f"Requirements\n- {text}").state == "unclear"


@pytest.mark.parametrize(
    "text",
    ["3 years of ward experience is desirable", "Ideally 3 years of ward experience"],
)
def test_a_sentence_that_wishes_for_the_years_is_preferred_under_a_weak_heading(text: str) -> None:
    asked = read_experience_asked("Nurse", f"Desired Qualifications:\n- {text}")

    assert [demand.requirement for demand in asked.demands] == ["preferred"]


@pytest.mark.parametrize(
    "heading", ["Preferred Qualifications & Experience", "Nice to have", "Bonus points:"]
)
def test_a_preferred_section_that_is_all_a_post_asks_is_in_doubt(heading: str) -> None:
    text = f"Teach two classes a week.\n\n{heading}\n- 4 years of experience in teaching"

    assert read_experience_asked("Teacher", text).state == "unclear"


@pytest.mark.parametrize(
    "asks",
    [
        "Requirements\n- A teaching certificate",
        "You must hold a teaching certificate.",
        "A minimum of a diploma.",
    ],
)
def test_a_preferred_section_beside_stated_requirements_asks_nothing(asks: str) -> None:
    text = f"{asks}\n\nNice to have\n- 4 years of experience in teaching"

    assert read_experience_asked("Teacher", text).state == "none_stated"


_PREFERRED_LISTS = tuple(
    f"{heading}\n{items}"
    for heading in ("Nice to have:", "Preferred Qualifications", "Good to have", "Bonus points")
    for items in ("- Tamil", "- A forklift ticket\n- First aid")
)

_LABELLED_LINES = (
    "Experience: 4 years",
    "Total Experience - 4-6 years",
    "Exp: 4 yrs",
    "Work experience: 4 years",
    "Minimum Experience: 4 years",
)


@pytest.mark.parametrize("listed", _PREFERRED_LISTS)
def test_a_labelled_experience_line_after_a_preferred_list_is_never_read_as_nothing(
    listed: str,
) -> None:
    for line in _LABELLED_LINES:
        for gap in ("\n", "\n\n"):
            text = f"Requirements\n- A clean record\n\n{listed}{gap}{line}\nJoin this month"

            assert read_experience_asked("Teacher", text).state != "none_stated", text


@pytest.mark.parametrize(
    "text",
    [
        "Nice to have:\n- Hindi\n\nWe are looking for 3 years of teaching experience.",
        "Good to have\n- Tally\n3 years of experience in billing is what we ask",
        "Perks:\nPF\nBonus\nExperience: 2 years",
        "Requirements\n- A licence\n\nBonus\nExperience of 2 years on the wards",
    ],
)
def test_a_line_that_has_left_the_preferred_list_is_in_doubt(text: str) -> None:
    assert read_experience_asked("Clerk", text).state == "unclear"


def test_a_bare_bonus_line_over_a_list_still_opens_it() -> None:
    text = "Requirements\n- A licence\n\nBonus\n\n- 2 years of crane experience"

    assert read_experience_asked("Rigger", text).state == "none_stated"


@pytest.mark.parametrize(
    "text",
    [
        "6 years clean record and 2 years experience",
        "3 years ITI course and 1 year of experience",
        "4 years B.Sc nursing with 1 year experience",
        "Minimum 21 years and 3 years experience",
    ],
)
def test_a_figure_does_not_borrow_the_experience_of_the_next(text: str) -> None:
    asked = read_experience_asked("Driver", f"Requirements\n- {text}")

    assert asked.state == "unclear"


@pytest.mark.parametrize(
    "text",
    [
        "Exp: 4 yrs max",
        "Experience: 4 years max.",
        "Experience max. 4 years",
        "Requirements\n- 4 years max of teaching experience",
    ],
)
def test_max_is_a_limit_wherever_it_stands(text: str) -> None:
    asked = read_experience_asked("Teacher", text)

    assert asked.deciding is None or asked.deciding.minimum_years == 0


@pytest.mark.parametrize(
    "text",
    [
        "4 years without a speeding ticket",
        "3 years without complaints",
        "3 years holding a PCV licence",
        "Van licence with at least 2 years on it",
        "3 years at college",
        "2 years of coursework in biology",
        "4 years of postgraduate training",
        "Tutoring: 3-5 years age group",
        "2 years with a clean licence",
    ],
)
def test_a_figure_that_is_not_said_to_be_work_decides_nothing(text: str) -> None:
    assert read_experience_asked("Driver", f"Requirements\n- {text}").state == "unclear"


@pytest.mark.parametrize(
    "text",
    [
        "4 years welding pressure vessels",
        "3+ years with PLC panels",
        "2 years on building sites",
        "5 years as a ward sister",
        "4+ years cooking",
    ],
)
def test_the_plain_forms_of_work_still_decide(text: str) -> None:
    assert read_experience_asked("Worker", f"Requirements\n- {text}").state == "decided"


_UNREAD_DEMANDS = (
    "A decade of theatre experience is expected.",
    "Twenty-five years of site experience",
    "Charge nurses need several years of ward experience.",
)


@pytest.mark.parametrize("unread", _UNREAD_DEMANDS)
def test_an_unread_demand_never_leaves_a_lower_figure_decided(unread: str) -> None:
    for lower in ("2 years of ward experience required.", "No prior experience required."):
        for text in (f"{lower} {unread}", f"Requirements\n{lower}\n{unread}"):
            asked = read_experience_asked("Nurse", text)

            assert asked.state == "unclear", text


@pytest.mark.parametrize(
    "text",
    [
        "Experience of supporting the aged: 4 years",
        "Experience in services for the aged 4 years",
        "Applicants aged: 4 years of experience",
    ],
)
def test_the_aged_are_people_and_not_an_age(text: str) -> None:
    assert read_experience_asked("Carer", text).state != "none_stated"


@pytest.mark.parametrize(
    "text",
    [
        "Our 4 years of experience rule covers every driver.",
        "We have 4 years in mind as the minimum experience.",
        "A 2 year placement in a school is required.",
        "Requirements\n- 3 years of theatre nursing BLS is a plus",
    ],
)
def test_a_rule_in_the_voice_of_the_company_is_never_read_as_nothing(text: str) -> None:
    assert read_experience_asked("Teacher", text).state != "none_stated"


@pytest.mark.parametrize("text", ["Freshers or 4 years of experience", "Grads or 2 years"])
def test_years_offered_instead_of_freshers_do_not_decide_alone(text: str) -> None:
    asked = read_experience_asked("Clerk", f"Requirements\n- {text}")

    assert asked.deciding is None or asked.deciding.minimum_years == 0


def test_experience_with_an_age_group_is_not_taken_as_a_length_of_it() -> None:
    text = "Requirements\n- Nursery experience: 3-5 years age group"

    assert read_experience_asked("Carer", text).state == "unclear"


def test_a_bulleted_experience_label_in_a_preferred_list_is_in_doubt() -> None:
    text = "Good to have:\n- Marathi\n- Experience: 4 years\nA uniform is required"

    assert read_experience_asked("Guard", text).state == "unclear"


def test_years_offered_to_those_who_are_not_new_graduates_are_in_doubt() -> None:
    text = "Requirements\n- Recent graduates welcome or 4 years of experience"

    assert read_experience_asked("Teller", text).state == "unclear"


def test_a_second_figure_offered_by_or_leaves_the_first_in_doubt() -> None:
    text = "Requirements\n- 4 years of plumbing experience and/or 1 year of college"

    assert read_experience_asked("Plumber", text).state == "unclear"


def test_the_age_of_a_company_takes_nothing_from_what_is_asked() -> None:
    text = (
        "Requirements\n- 3 years of kitchen experience\n\n"
        "Saffron is a family business with over three decades of experience."
    )

    assert _reading(read_experience_asked("Cook", text)) == 3
