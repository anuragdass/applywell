"""What live readings got wrong, with the answers the models gave then."""

import pytest

from applywell.config import Settings
from applywell.schemas.requirements import Alternative
from applywell.services.posting_requirements.wrapping import unwrapped
from tests.services.posting_requirements.answers import claim, found, names_of, read
from tests.services.resume_facts.fake_model import UseModel

WRAPPED = """Are you the person guests remember? You will need fluent
English; French or Arabic would be a strong advantage. You should have supervised a front desk
for at least one year."""


async def test_a_sentence_wrapped_over_lines_is_proven_and_shown_whole(
    settings: Settings, use_model: UseModel
) -> None:
    result = await read(
        use_model,
        settings,
        WRAPPED,
        claim(3, "English", kind="language"),
        claim(3, "French", "Arabic", kind="language"),
        claim(4, "supervised a front desk", kind="experience", years=1),
    )

    assert result.dropped == ()
    assert found(result) == [
        ("must", ("English",), False, None),
        ("nice", ("French", "Arabic"), False, None),
        ("must", ("supervised a front desk",), False, 1.0),
    ]
    assert [one.evidence for one in result.requirements] == [
        "You will need fluent English;",
        "French or Arabic would be a strong advantage.",
        "You should have supervised a front desk for at least one year.",
    ]


async def test_wrapped_choices_are_read_on_the_line_the_model_names(
    settings: Settings, use_model: UseModel
) -> None:
    posting = (
        "You must speak fluent English. You have at least one year in inside\n"
        "sales or telecalling, ideally B2B. A two wheeler and a valid licence\n"
        "are needed for field visits."
    )

    result = await read(
        use_model,
        settings,
        posting,
        claim(3, "inside sales", "telecalling", kind="experience", years=1),
        claim(4, "two wheeler", kind="other"),
        claim(4, "valid licence", kind="certificate"),
    )

    assert found(result) == [
        ("must", ("inside sales", "telecalling"), False, 1.0),
        ("must", ("two wheeler",), False, None),
        ("must", ("valid licence",), False, None),
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Requirements\n\n- Knowledge of the whole of the ledger\n- and of the bank",
        "Python developers wanted for the team\nDjango is what we use every single day",
        "Forklift licence required for this role, as is a good head for heights\n\nSales",
        "Experience: 2 to 4 years of the kind that is described further below\nLocation: Pune",
        "A list of things that we hope that you might well bring along with you,\nRequirements:",
    ],
    ids=["list_items", "short_lines", "blank_line", "labels", "headings"],
)
def test_separate_lines_stay_separate(text: str) -> None:
    lines = f"Title\n\n{text}"

    assert unwrapped(lines) == lines


@pytest.mark.parametrize(
    ("description", "name", "expected"),
    [
        (
            "5+ years running sites, ideally in education or healthcare",
            "running sites",
            "must",
        ),
        ("5+ years running sites, ideally in education or healthcare", "education", "nice"),
        ("Java (preferably 17 or later)", "Java", "must"),
        ("Knowledge of French preferably", "French", "nice"),
    ],
)
async def test_a_softener_applies_to_its_own_part(
    description: str, name: str, expected: str, settings: Settings, use_model: UseModel
) -> None:
    posting = f"Requirements:\n- {description}"

    result = await read(use_model, settings, posting, claim(4, name))

    assert [one.strength for one in result.requirements] == [expected]


@pytest.mark.parametrize(
    ("posting", "named", "expected"),
    [
        ("Would be lovely\n\n- Experience of rabbits", (5, "rabbits"), "nice"),
        ("Your day\n\n- Book appointments in RoboVet", (5, "RoboVet"), "used"),
        ("A licence is needed for field visits.", (3, "licence"), "must"),
    ],
)
async def test_the_wording_a_live_reading_missed(
    posting: str,
    named: tuple[int, str],
    expected: str,
    settings: Settings,
    use_model: UseModel,
) -> None:
    result = await read(
        use_model,
        settings,
        posting,
        claim(*named, strength="used" if expected == "used" else "must"),
    )

    assert [one.strength for one in result.requirements] == [expected]


@pytest.mark.parametrize(
    ("posting", "name"),
    [
        ("Location: Gurugram", "Gurugram"),
        ("Location: Pune (hybrid)", "Pune (hybrid)"),
        ("Notice period: Immediate to 30 days preferred", "Notice period: Immediate to 30 days"),
    ],
)
async def test_the_facts_of_a_job_are_no_requirements(
    posting: str, name: str, settings: Settings, use_model: UseModel
) -> None:
    text = f"{posting}\nYou must drive."

    result = await read(use_model, settings, text, claim(3, name), claim(4, "drive"))

    assert [names_of(one) for one in result.requirements] == [("drive",)]
    assert [drop.reason for drop in result.dropped] == ["not_asked"]


async def test_a_place_the_applicant_must_be_in_is_kept(
    settings: Settings, use_model: UseModel
) -> None:
    result = await read(use_model, settings, "Location: you must live in Leeds", claim(3, "Leeds"))

    assert [names_of(one) for one in result.requirements] == [("Leeds",)]


@pytest.mark.parametrize(
    ("written", "named", "years"),
    [
        ("Experience: 2 to 4 years", ("2 to 4 years", None), 2.0),
        ("Experience: 4-7 years", ("4-7 years", None), 4.0),
        ("Total experience - 3+ yrs", ("Total experience", 3), 3.0),
        ("Minimum 5 years of experience", ("experience", 5), 5.0),
    ],
)
async def test_experience_of_no_named_subject_is_kept_without_one(
    written: str,
    named: tuple[str, float | None],
    years: float,
    settings: Settings,
    use_model: UseModel,
) -> None:
    name, claimed = named
    general = claim(3, name, kind="experience", years=claimed)

    result = await read(use_model, settings, written, general)

    [requirement] = result.requirements
    assert requirement.any_of == (Alternative(name=None, years=years),)
    assert (requirement.kind, requirement.strength) == ("experience", "must")
    assert requirement.evidence == written


@pytest.mark.parametrize("written", ["Experience: in a busy office", "3 years of Java"])
async def test_experience_of_something_is_never_made_general(
    written: str, settings: Settings, use_model: UseModel
) -> None:
    posting = f"{written}\nYou must drive."
    name = "experience" if "xperience" in written else "3 years"

    result = await read(use_model, settings, posting, claim(3, name, years=3), claim(4, "drive"))

    assert [names_of(one) for one in result.requirements] == [("drive",)]


async def test_or_both_makes_one_choice(settings: Settings, use_model: UseModel) -> None:
    posting = "qPCR, flow cytometry, or both, would be desirable"

    result = await read(use_model, settings, posting, claim(3, "qPCR", "flow cytometry"))

    assert found(result) == [("nice", ("qPCR", "flow cytometry"), False, None)]


WARD = "A degree in nursing, or 6 years on a ward"


@pytest.mark.parametrize(
    "claims",
    [
        [
            {
                "lines": [4],
                "kind": "education",
                "any_of": [{"name": "degree in nursing"}, {"name": "ward", "years": 6}],
                "strength": "must",
            }
        ],
        [
            claim(4, "degree in nursing", kind="education"),
            claim(4, "ward", kind="experience", years=6),
        ],
    ],
    ids=["one_item", "split"],
)
async def test_each_alternative_has_its_own_years(
    claims: list[dict[str, object]], settings: Settings, use_model: UseModel
) -> None:
    result = await read(use_model, settings, f"Requirements\n- {WARD}", *claims)

    [requirement] = result.requirements
    assert requirement.any_of == (
        Alternative(name="degree in nursing", years=None),
        Alternative(name="ward", years=6),
    )
    assert (requirement.strength, requirement.evidence) == ("must", f"- {WARD}")
    assert result.dropped == ()


@pytest.mark.parametrize("name", ["", "6 years"], ids=["unnamed", "the_length_itself"])
async def test_a_length_of_nothing_beside_a_name_is_accepted_as_others(
    name: str, settings: Settings, use_model: UseModel
) -> None:
    item = claim(4, "degree in nursing", kind="education")
    item["any_of"] = [{"name": "degree in nursing"}, {"name": name, "years": 6}]
    posting = "Requirements\n- A degree in nursing (6 years may replace it)\n- punctual"

    result = await read(use_model, settings, posting, item, claim(5, "punctual"))

    assert found(result)[0] == ("must", ("degree in nursing",), True, None)


async def test_a_length_offered_instead_of_something_is_no_must_for_everyone(
    settings: Settings, use_model: UseModel
) -> None:
    posting = "Requirements\n- A degree in nursing, or at least 6 years of experience\n- punctual"
    general = claim(4, kind="experience", years=6)

    result = await read(use_model, settings, posting, general, claim(5, "punctual"))

    assert found(result) == [("must", ("punctual",), False, None), ("unclear", (), False, 6)]


async def test_a_name_that_cannot_be_proven_leaves_the_line_that_asked(
    settings: Settings, use_model: UseModel
) -> None:
    line = "- You must be authorized to work there without sponsorship"
    posting = f"Requirements\n{line}\n- punctual"
    named = claim(4, "authorized to work in Norway without sponsorship", kind="eligibility")

    result = await read(use_model, settings, posting, named, claim(5, "punctual"))

    [drop] = result.dropped
    assert (drop.kind, drop.reason, drop.evidence) == ("eligibility", "not_on_lines", line)


async def test_years_before_a_bare_choice_count_for_each(
    settings: Settings, use_model: UseModel
) -> None:
    posting = "You need 3+ years of Java or Kotlin."

    result = await read(use_model, settings, posting, claim(3, "Java", "Kotlin", years=3))

    assert found(result) == [("must", ("Java", "Kotlin"), False, 3.0)]


@pytest.mark.parametrize(
    ("sentence", "names", "kept"),
    [
        (
            "BSc in Biology, Biochemistry or a related discipline",
            ("BSc in Biology", "BSc in Biochemistry", "a related discipline"),
            ("BSc in Biology", "Biochemistry"),
        ),
        (
            "NVQ in Plumbing, Heating or Gas Fitting",
            ("NVQ in Plumbing", "NVQ in Heating", "NVQ in Gas Fitting"),
            ("NVQ in Plumbing", "Heating", "Gas Fitting"),
        ),
    ],
    ids=["degree", "trade_certificate"],
)
async def test_a_head_said_once_is_shared_by_its_list(
    sentence: str,
    names: tuple[str, ...],
    kept: tuple[str, ...],
    settings: Settings,
    use_model: UseModel,
) -> None:
    posting = f"You must hold a {sentence}."

    result = await read(use_model, settings, posting, claim(3, *names))

    [requirement] = result.requirements
    assert names_of(requirement) == kept
    assert requirement.others_accepted == ("related" in sentence)


@pytest.mark.parametrize(
    ("posting", "others"),
    [
        ("You must hold a BSc in Biology. Biochemistry is what our team studies.", True),
        ("You must hold a BSc in Biology or have run Biochemistry assays.", True),
        ("You must hold a BSc in Biology, or know our Biochemistry team.", True),
    ],
    ids=["another_sentence", "other_words", "after_the_list"],
)
async def test_a_head_is_not_joined_to_a_word_outside_its_list(
    posting: str, others: bool, settings: Settings, use_model: UseModel
) -> None:
    result = await read(
        use_model, settings, posting, claim(3, "BSc in Biology", "BSc in Biochemistry")
    )

    assert found(result) == [("must", ("BSc in Biology",), others, None)]
    assert [drop.reason for drop in result.dropped] == ["not_on_lines"]


@pytest.mark.parametrize(
    "claims",
    [
        [claim(3, "Java"), claim(3, "Golang"), claim(3, "Kotlin")],
        [claim(3, "Java", "Golang", "Kotlin")],
        [claim(3, "Java"), claim(9, "Go")],
    ],
    ids=["its_own_item", "with_the_others", "wrong_lines"],
)
async def test_a_choice_that_lost_an_alternative_accepts_others(
    claims: list[dict[str, object]], settings: Settings, use_model: UseModel
) -> None:
    result = await read(use_model, settings, "You must know Java, Go or Kotlin.", *claims)

    assert result.requirements[0].others_accepted


@pytest.mark.parametrize(
    "claims",
    [
        [claim(3, "welding")],
        [claim(3, "welding"), claim(3, "a related trade")],
        [claim(3, "welding", "a related trade")],
    ],
    ids=["left_out", "its_own_item", "with_the_name"],
)
async def test_a_list_left_open_accepts_others_however_it_is_answered(
    claims: list[dict[str, object]], settings: Settings, use_model: UseModel
) -> None:
    posting = "You must know welding, fabrication or a related trade."

    result = await read(use_model, settings, posting, *claims)

    assert [one.others_accepted for one in result.requirements] == [True]
