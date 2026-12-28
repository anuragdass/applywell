import json

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel, TypeAdapter

from applywell.clients.chat_model import (
    ModelProviderError,
    QuotaUsedUpError,
)
from applywell.config import Settings
from applywell.schemas.resume_answer import ResumeAnswer
from applywell.schemas.resume_facts import CheckedResume, Doubt, DropReason, FactPart
from applywell.schemas.resumes import ResumeText
from applywell.services.resume_facts import asking, extract_resume_facts
from applywell.services.resume_facts.checking import ResumeCheck
from applywell.services.resume_facts.private import without_personal_details
from applywell.services.resume_text import read_resume
from tests.clients.model_server import ModelServer, model_server
from tests.services.resume_facts.claims import check, drops, entry, listed, stated
from tests.services.resume_facts.fake_model import UseModel, items_reply, reply
from tests.services.resume_facts.test_private import PRIVATE_TABLE
from tests.services.resume_text.files import Line, Page, docx, lines_down, paragraph, pdf, table

NAME = stated("Asha Testperson", 1)
NOT_READ = (FactPart.SKILL, DropReason.LIST_NOT_READ)
OTHER = (FactPart.SKILL, DropReason.WRONG_KIND)
INVENTED = (FactPart.SKILL, DropReason.VALUE_NOT_ON_LINES)
PRIVATE = (FactPart.SKILL, DropReason.PRIVATE_DETAIL)

SKILLS_TABLE = """TECHNICAL SKILLS
Climbing & Felling\trope access, crown reduction, brush clearing, stump grinding, Mobile-Elevated
Platforms
(MEWP), hedge laying
Plant & Kit\tWinches (Tirfor, capstan, snatch/pulley, log arch), Chippers (PTO),
Loppers
Soil\tlime dosing, mulching
Nursery\tMisting
Surveys\tResistograph; decay mapping with sounding hammers"""
RESUME = f"""Asha Testperson
{SKILLS_TABLE}

EXPERIENCE
Tree Surgeon, Example Estates\tMar 2019 - Present
• Cleared the storm damage, the drives and the verges.
EDUCATION
Example College, Diploma in Forestry, 2016"""
SKILLS = [
    "rope access",
    "crown reduction",
    "brush clearing",
    "stump grinding",
    "Mobile-Elevated Platforms (MEWP)",
    "hedge laying",
    "Winches (Tirfor, capstan, snatch/pulley, log arch)",
    "Chippers (PTO)",
    "Loppers",
    "lime dosing",
    "mulching",
    "Misting",
    "Resistograph",
    "decay mapping with sounding hammers",
]
JOB = entry(
    12, 13, 12, employer="Example Estates", title="Tree Surgeon", dates="Mar 2019 - Present"
)


def block(first: int, last: int) -> dict[str, object]:
    return {"first_line": first, "last_line": last}


def read(text: str, items: list[dict[str, str]], **answer: object) -> CheckedResume:
    return check(text, items, full_name=NAME, **answer)


def skills_of(body: str, items: list[dict[str, str]]) -> CheckedResume:
    return read(f"Asha Testperson\nSkills\n{body}", items)


def values(result: CheckedResume) -> list[str]:
    return [fact.value for fact in result.skills]


def lines_sent(text: str, **answer: object) -> str:
    first = ResumeAnswer.model_validate({"full_name": NAME, **answer})
    return ResumeCheck(first, text).skill_lines


@pytest.mark.parametrize(
    "pointed", [[], [block(3, 10)], [block(1, 7)], [block(5, 10)], [block(40, 45)], [block(0, 0)]]
)
def test_a_section_under_a_skills_heading_is_sent_whatever_the_answer_points_at(
    pointed: list[dict[str, object]],
) -> None:
    result = read(RESUME, listed(*SKILLS), experience=[JOB], skills=pointed)

    assert values(result) == SKILLS
    assert not [part for part, _ in drops(result) if part is FactPart.SKILL]
    for fact in result.skills:
        assert RESUME[fact.evidence.start : fact.evidence.end] == fact.evidence.text


@pytest.mark.parametrize("remark", ["(MEWP)", "MEWP"])
def test_a_bracket_wrapped_onto_the_next_line_joins_its_item(remark: str) -> None:
    items = [name.replace(" (MEWP)", "") for name in SKILLS]
    items.insert(5, remark)

    result = read(RESUME, listed(*items), experience=[JOB])

    assert values(result) == SKILLS
    assert result.dropped == ()


def test_contacts_private_lines_and_jobs_nobody_points_at_are_not_sent() -> None:
    text = without_personal_details(
        "Asha Testperson\nasha@example.com\nSkills: Python, Go\nDate of Birth: 04/07/1996\n"
        "Cook, Beta\nBaked bread daily.\nEDUCATION\nExample University, BSc"
    )

    sent = lines_sent(
        text,
        experience=[entry(5, 6, 5, employer="Beta", title="Cook")],
        education=[entry(8, 8, institution="Example University")],
        skills=[block(1, 3)],
    )

    assert sent == "Skills: Python, Go"


def test_a_heading_alone_is_not_sent_or_taken_for_an_item() -> None:
    text = "Asha Testperson\nTECHNICAL SKILLS\nPython"

    result = read(text, listed("TECHNICAL SKILLS", "Python"), skills=[block(2, 3)])

    assert lines_sent(text) == "Python"
    assert values(result) == ["Python"]
    assert drops(result) == [INVENTED]


@pytest.mark.parametrize("gap", [": ", "\t"])
@pytest.mark.parametrize("first", [True, False])
def test_a_languages_row_among_skills_holds_skills_unless_they_are_spoken(
    first: bool, gap: str
) -> None:
    rows = [f"Languages{gap}Java, Kotlin, Go", f"Frameworks{gap}Spring Boot, Ktor"]
    text = "\n".join(["Asha Testperson", "Skills", *(rows if first else rows[::-1])])
    row = 3 if first else 4

    result = read(
        text,
        listed("Java", "Kotlin", "Go", "Spring Boot", "Ktor"),
        languages=[{"lines": [row], "names": ["Java", "Kotlin", "Go"]}],
    )

    assert sorted(values(result)) == ["Go", "Java", "Kotlin", "Ktor", "Spring Boot"]
    assert result.languages == ()
    assert result.dropped == ()


def test_spoken_languages_and_certificates_in_a_skills_section_are_what_they_are() -> None:
    items = [
        *listed("Python"),
        *listed("English", "Hindi", kind="spoken_language"),
        *listed("Scrum Master", kind="certification"),
    ]

    result = skills_of("Python\nLanguages: English, Hindi\nScrum Master", items)

    assert values(result) == ["Python"]
    assert [fact.value for fact in result.languages] == ["English", "Hindi"]
    assert [fact.value for fact in result.certifications] == ["Scrum Master"]


@pytest.mark.parametrize(
    "row",
    [
        "Interests: Chess, Hiking",
        "Awards\tBest Cook, Star Cook",
        "Address: Pune, India",
        "References: Ram Lal, Sita",
        "Pay: $90,000, negotiable",
        "Faith\tHindu",
        "Blood type: O+",
    ],
)
def test_rows_of_another_kind_are_not_skills(row: str) -> None:
    text = without_personal_details(f"Asha Testperson\nSkills\nTools: Git, Make\n{row}")
    other = row.replace("\t", ": ").partition(": ")[2].split(", ")

    result = read(text, [*listed("Git", "Make"), *listed(*other, kind="other")])

    assert values(result) == ["Git", "Make"]


def test_marked_soft_skills_do_not_end_the_section() -> None:
    body = "• Teamwork\n• Leadership\n• Communication skills\n• Planning"
    names = ["Teamwork", "Leadership", "Communication skills", "Planning"]

    result = skills_of(body, listed(*names))

    assert values(result) == names
    assert result.dropped == ()


@pytest.mark.parametrize(
    ("body", "names"),
    [
        ("Python\nGo\nDocker", ["Python", "Go", "Docker"]),
        ("Python | Go | Docker", ["Python", "Go", "Docker"]),
        (
            "Python\tGo\tRust\nDocker\tHelm\tArgo",
            ["Python", "Go", "Rust", "Docker", "Helm", "Argo"],
        ),
        ("Windows Server 2019, Azure\nSQL", ["Windows Server 2019", "Azure", "SQL"]),
        (
            "• Python\n• Excellent written and verbal communication\n• Go",
            ["Python", "Excellent written and verbal communication", "Go"],
        ),
        ("Python\nCommunication skills\nGo", ["Python", "Communication skills", "Go"]),
        ("Soil: lime, mulch; Water: drip, mist", ["lime", "mulch", "drip", "mist"]),
        ("Python: Django, Flask\nJava: Spring", ["Python", "Django", "Flask", "Java", "Spring"]),
        ("Skill | Level\nPython | Expert", ["Python"]),
    ],
)
def test_lists_of_any_shape_give_what_the_model_names(body: str, names: list[str]) -> None:
    result = skills_of(body, listed(*names))

    assert values(result) == names


def test_a_list_on_the_heading_s_own_line_is_sent_and_its_label_is_marked() -> None:
    text = "Asha Testperson\nSkills: Soil: lime, mulch\nEDUCATION\nExample University"

    result = read(text, listed("Skills", "Soil: lime", "mulch"))

    assert values(result) == ["Soil", "lime", "mulch"]
    assert doubtful(result) == ["Soil"]
    assert drops(result) == [OTHER]


def test_a_skill_that_heads_its_list_is_kept_when_both_come_as_one_item() -> None:
    result = skills_of("Python: Django, Flask", listed("Python: Django", "Flask"))

    assert values(result) == ["Python", "Django", "Flask"]
    assert doubtful(result) == ["Python"]


def test_the_name_of_a_group_is_left_out_when_it_comes_with_its_first_item() -> None:
    result = skills_of("Databases: PostgreSQL, MySQL", listed("Databases: PostgreSQL", "MySQL"))

    assert values(result) == ["PostgreSQL", "MySQL"]
    assert drops(result) == [OTHER]


def test_what_a_label_leads_is_missed_when_it_was_not_named() -> None:
    result = skills_of("Python: Django, Flask", listed("Python", "Flask"))

    assert values(result) == ["Python", "Flask"]
    assert drops(result) == [(FactPart.SKILL, DropReason.LIST_NOT_READ)]


def test_the_other_column_beside_skills_is_left_out_by_its_kind() -> None:
    text = "Asha Testperson\nSkills\tExperience\nPython\tPlanned menus"
    items = [*listed("Python"), *listed("Planned menus", kind="other")]

    result = read(text, items)

    assert values(result) == ["Python"]
    assert drops(result) == [OTHER]


def test_what_no_item_covers_is_counted() -> None:
    result = skills_of("Oak, Ash, Elm\nBeech\tYew\nSoil: lime, peat", listed("Ash", "lime"))

    assert values(result) == ["Ash", "lime"]
    assert drops(result) == [NOT_READ] * 5


@pytest.mark.parametrize("items", [None, []], ids=["no usable answer", "nothing"])
def test_an_answer_without_items_never_leaves_skills_missing_uncounted(
    items: list[dict[str, str]] | None,
) -> None:
    first = ResumeAnswer.model_validate({"full_name": NAME})

    result = ResumeCheck(first, "Asha Testperson\nSkills\nPython").finish(None)
    if items is not None:
        result = skills_of("Python", items)

    assert result.skills == ()
    assert drops(result) == [NOT_READ]


@pytest.mark.parametrize(
    "text",
    ["Asha Testperson\nSkills\n\nEXPERIENCE", "Asha Testperson\nSkills\nCaste: Brahmin"],
)
def test_a_skills_heading_with_no_line_to_send_is_counted(text: str) -> None:
    result = read(without_personal_details(text), [])

    assert lines_sent(without_personal_details(text)) in ("", "EXPERIENCE")
    assert result.skills == ()
    assert drops(result)


def test_skill_lines_that_a_job_claims_under_the_heading_are_counted() -> None:
    text = "Asha Testperson\nSkills\nPython\nGo\nCook, Beta"

    result = read(
        text,
        listed("Python"),
        experience=[entry(4, 5, 5, employer="Beta", title="Cook")],
    )

    assert values(result) == ["Python"]
    assert drops(result).count(NOT_READ) == 2


def test_a_range_that_runs_on_into_a_job_makes_no_skill_of_what_the_job_states() -> None:
    text = (
        "Asha Testperson\nasha@example.com\nSkills\nPython, Go\nCook, Example Kitchen, Pune\n"
        "• Planned the menus for every week."
    )
    job = entry(5, 6, 5, employer="Example Kitchen", title="Cook", location="Pune")
    duty = "Planned the menus for every week."
    items = [*listed("Python", "Go", "Cook", "Example Kitchen", "Pune", duty)]

    result = read(text, items, experience=[job], skills=[block(1, 6)])

    assert values(result) == ["Python", "Go"]
    assert drops(result) == [(FactPart.SKILL, DropReason.ALREADY_ANOTHER_FACT)] * 4
    assert "asha@example.com" not in lines_sent(text, experience=[job], skills=[block(1, 6)])


def test_an_answer_that_proved_nothing_does_not_have_its_headings_read() -> None:
    first = ResumeAnswer.model_validate({})

    assert ResumeCheck(first, RESUME).skill_lines == ""


def test_an_invented_item_and_a_merged_one_are_not_skills() -> None:
    result = skills_of("Python, Go\nDocker", listed("Kubernetes", "Python Go", "Go Python"))

    assert result.skills == ()
    assert drops(result).count(INVENTED) == 3


def test_two_items_given_as_one_are_taken_apart() -> None:
    result = skills_of("Python, Go", listed("Python, Go"))

    assert values(result) == ["Python", "Go"]


def test_an_item_merged_over_a_wide_gap_is_refused() -> None:
    result = skills_of("Python\tGo", listed("Python Go"))

    assert result.skills == ()
    assert (FactPart.SKILL, DropReason.MORE_THAN_ONE_FACT) in drops(result)


def test_an_item_merged_over_two_lines_that_show_no_wrap_is_refused() -> None:
    result = skills_of("Python\nDocker", listed("Python Docker"))

    assert result.skills == ()


def test_everything_called_other_leaves_each_item_counted() -> None:
    result = skills_of("Python, Go", listed("Python", "Go", kind="other"))

    assert result.skills == ()
    assert drops(result) == [OTHER, OTHER]


def test_a_private_value_named_a_skill_is_not_one() -> None:
    text = without_personal_details(
        "Asha Testperson\nSkills\nPython\nReligion: Hindu\nVisa status\tH1B"
    )

    result = read(text, listed("Python", "Hindu", "H1B"))

    assert values(result) == ["Python"]
    assert "Hindu" not in lines_sent(text)
    assert "H1B" not in lines_sent(text)
    assert drops(result).count(PRIVATE) == 2


def private_shapes(line: str) -> list[str]:
    standalone = [f"Python, Go\n{line}", f"Python, Go\nPersonal Info\n{line}"]
    if "\n" in line:
        return standalone
    label, colon, value = line.partition(":")
    cells = f"{label.strip()}\t{value.strip()}" if colon and value.strip() else line
    first, _, rest = line.partition(" ")
    return [
        *standalone,
        f"Python, Go\n{cells}",
        f"Python, Go\nPersonal Info\n{cells}",
        f"Python, Go, {first}\n{rest}, Docker, Kafka",
        f"Python, Go, Rust ({line}), Kafka",
        f"Python, {line}, Go",
        f"Python | Go | {line} | Docker",
        f"Data: Python, Go, {line}",
        f"Data\tPython, Go,\n{line}",
    ]


@pytest.mark.parametrize(
    ("line", "marks"), [row for row in PRIVATE_TABLE if "_" in row[1] or "~" in row[1]]
)
def test_nothing_private_is_sent_or_becomes_a_skill_in_any_shape_of_list(
    line: str, marks: str
) -> None:
    private = "".join(
        written if mark in "_~" else " " for written, mark in zip(line, marks, strict=True)
    )
    # A bare "Visa" or "Salary" tells nothing once its value is gone.
    ordinary = {"to", "in", "of", "the", "a", "visa", "salary"}
    # Nor can a word be kept from the skills that the same line also writes openly.
    openly = "".join(
        " " if mark in "_~" else written for written, mark in zip(line, marks, strict=True)
    )
    secrets = {word.strip(".,:;|()-").casefold() for word in private.split()} - {""} - ordinary
    secrets -= {word.strip(".,:;|()-").casefold() for word in openly.split()}

    for body in private_shapes(line):
        text = without_personal_details(f"Asha Testperson\nSkills\n{body}")
        given = [*body.replace("\n", ", ").replace("|", ",").split(", "), *body.split()]
        answer = [block(3, 3 + body.count("\n"))]

        result = read(text, listed(*given), skills=answer)

        for found in [*values(result), *lines_sent(text, skills=answer).split()]:
            words = {word.strip(".,:;|()-").casefold() for word in found.split()}
            assert not words & secrets, (body, found)


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, required_environment: None) -> Settings:
    monkeypatch.setenv("LLM_MODEL", "groq:openai/gpt-oss-120b")
    monkeypatch.setenv("LLM_API_KEY", "a-key")
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    return Settings()


def resume(text: str) -> ResumeText:
    return ResumeText(format="pdf", text=text, page_count=1)


LISTING = "Asha Testperson\nSkills\nPython, Go"
FIRST: dict[str, object] = {"full_name": NAME, "skills": [block(3, 3)]}


async def test_the_second_call_is_given_the_skill_lines_alone_between_unguessable_tags(
    settings: Settings, use_model: UseModel
) -> None:
    model = use_model(reply(FIRST), items_reply("Python", "Go"))

    result = await extract_resume_facts(resume(LISTING), settings)

    assert values(result) == ["Python", "Go"]
    [_, [system, human]] = model.prompts
    body, _, task = str(human.content).rpartition("\n")
    opening, *lines, closing = body.split("\n")
    assert lines == ["Python, Go"]
    assert opening.startswith("<lines-")
    assert closing == opening.replace("<", "</")
    assert f"between the {opening.strip('<>')} tags" in str(system.content)
    assert "Asha" not in str(human.content) + str(system.content)
    assert task.startswith("Now list every item")


async def test_without_skill_lines_there_is_no_second_call(
    settings: Settings, use_model: UseModel
) -> None:
    model = use_model(reply({"full_name": NAME}))

    result = await extract_resume_facts(resume("Asha Testperson\nReads widely"), settings)

    assert len(model.prompts) == 1
    assert result.skills == ()


async def test_an_unusable_second_answer_keeps_the_other_facts_and_is_counted(
    settings: Settings, use_model: UseModel
) -> None:
    nothing = AIMessage(content="No.", response_metadata={"finish_reason": "stop"})
    model = use_model(reply(FIRST), nothing, nothing)

    result = await extract_resume_facts(resume(LISTING), settings)

    assert len(model.prompts) == 3
    assert result.full_name is not None
    assert result.skills == ()
    assert drops(result) == [NOT_READ]


def items_server(server: ModelServer, monkeypatch: pytest.MonkeyPatch) -> Settings:
    server.tool_name, server.answer = "ResumeAnswer", json.dumps(FIRST)
    server.items = json.dumps({"items": [{"text": "Python", "kind": "skill"}]})
    monkeypatch.setenv("LLM_BASE_URL", server.url)
    return Settings()


@pytest.mark.parametrize(("status", "error"), [(429, QuotaUsedUpError), (500, ModelProviderError)])
async def test_a_provider_that_fails_the_second_call_is_raised(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    error: type[ModelProviderError],
) -> None:
    with model_server() as server:
        server.later_statuses = [status]
        server.headers = [("retry-after", "3600")]
        configured = items_server(server, monkeypatch)

        with pytest.raises(error):
            await extract_resume_facts(resume(LISTING), configured)

        assert len(server.requests) == 2


async def test_a_quota_met_by_the_second_try_of_the_items_is_raised_not_hidden(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with model_server() as server:
        server.later_statuses = [200, 429]
        server.headers = [("retry-after", "3600")]
        configured = items_server(server, monkeypatch)
        server.items = "not the answer"

        with pytest.raises(QuotaUsedUpError):
            await extract_resume_facts(resume(LISTING), configured)

        assert len(server.requests) == 3


async def test_a_cut_off_second_answer_is_not_asked_for_again(
    settings: Settings, use_model: UseModel
) -> None:
    cut = AIMessage(content="", response_metadata={"finish_reason": "length"})
    model = use_model(reply(FIRST), cut)

    result = await extract_resume_facts(resume(LISTING), settings)

    assert len(model.prompts) == 2
    assert drops(result) == [NOT_READ]


@pytest.mark.parametrize(
    "line",
    [
        "Caste{}Brahmin",
        "Religion{}Lingayat",
        "Religion{}Roman Catholic Christian",
        "Visa status{}H1B",
        "Visa type{}H1B",
        "Date of birth{}fourth of July",
        "Father's name{}Ram Lal",
        "Nationality{}Martian",
        "Work authorised{}yes",
        "Passport Number{}M1234567",
        "Blood group{}O+",
        "Current CTC{}12 LPA",
    ],
)
@pytest.mark.parametrize("gap", [": ", "\t"], ids=["colon", "tab"])
@pytest.mark.parametrize("beside", [False, True], ids=["alone", "beside skills"])
def test_a_private_field_is_not_sent_and_what_comes_back_of_it_is_refused(
    line: str, gap: str, beside: bool
) -> None:
    field = line.format(gap)
    value = field.partition(gap)[2]
    row = f"Kafka, Redis\t{field}" if beside else field
    text = without_personal_details(f"Asha Testperson\nSkills\nPython, Go\n{row}")
    kept = ["Python", "Go", "Kafka", "Redis"] if beside else ["Python", "Go"]

    result = read(text, listed(*kept, value))

    assert value not in lines_sent(text)
    assert values(result) == kept
    assert result.languages == result.certifications == ()
    assert PRIVATE in drops(result)


@pytest.mark.parametrize(
    "line",
    [
        "F1 score, precision, recall",
        "Metrics: F1 score",
        "L2 switching: VLAN, STP",
        "Payroll and salary tools: ADP, Workday",
        "Payroll\tADP, Workday",
        "Resident engineer tools: Jira",
        "Java GC tuning, profiling",
        "Birth records systems: Epic",
        "National accounts: Salesforce",
        "Visa: payments integration lead",
        "Current salary survey lead",
        "Sponsorship: events, fundraising",
    ],
)
def test_skills_that_use_a_private_word_are_sent_and_kept(line: str) -> None:
    text = f"Asha Testperson\nSkills\n{line}"
    name = line.replace("\t", ": ").rpartition(": ")[2].split(", ")[0]

    result = read(text, listed(name))

    assert lines_sent(text) == line
    assert values(result) == [name]
    assert PRIVATE not in drops(result)


@pytest.mark.parametrize(
    "body",
    ["python, node.js, react\nGit, Make", "react.js, vue.js, css\nGit, asp.net"],
)
def test_a_name_that_looks_like_a_web_address_is_a_skill(body: str) -> None:
    names = body.replace("\n", ", ").split(", ")

    result = skills_of(body, listed(*names))

    assert values(result) == names
    assert result.dropped == ()


@pytest.mark.parametrize(
    "contact",
    ["github.com/asha", "asha@example.com", "+91 98765 43210", "www.asha.dev", "asha.dev"],
)
def test_only_the_contact_itself_is_withheld_from_a_skills_line(contact: str) -> None:
    text = f"Asha Testperson\n{contact}\nSkills\nPython, {contact}, Go"
    answer = {"skills": [block(4, 4)], "links": [{"url": "asha.dev", "line": 2}]}

    result = read(text, listed("Python", "Go"), **answer)

    assert lines_sent(text, **answer).replace(" ", "") == "Python,,Go"
    assert values(result) == ["Python", "Go"]
    assert [drop for drop in drops(result) if drop[0] is FactPart.SKILL] == [PRIVATE]


def test_the_home_city_stays_in_a_skills_line() -> None:
    text = "Asha Testperson\nPune\nSkills\nPython, Pune, Go"
    answer = {"residence": {"city": "Pune", "line": 2}}

    assert lines_sent(text, **answer) == "Python, Pune, Go"


@pytest.mark.parametrize(
    "names",
    [
        ["Teamwork", "Leadership", "Communication skills", "Planning"],
        ["TEAMWORK", "COMMUNICATION SKILLS", "PLANNING"],
        ["Communication skills", "Planning"],
    ],
)
def test_a_soft_skill_that_reads_as_a_heading_is_an_item_inside_the_range(
    names: list[str],
) -> None:
    text = "\n".join(["Asha Testperson", "Skills", *names])

    result = read(text, listed(*names), skills=[block(3, 2 + len(names))])

    assert values(result) == names
    assert result.dropped == ()


def test_a_soft_skill_that_reads_as_a_heading_does_not_end_an_unpointed_section() -> None:
    names = ["Teamwork", "COMMUNICATION SKILLS", "Planning"]

    result = skills_of("\n".join(names), listed(*names))

    assert values(result) == names


PRIVATE_ROWS = [
    ("Date of Birth | 04/07/1996", "04/07/1996"),
    ("Religion | Hindu", "Hindu"),
    ("Visa status | H1B", "H1B"),
    ("PAN | ABCDE1234F", "ABCDE1234F"),
    ("Father's Name | Ram Lal", "Ram Lal"),
    ("Caste\t|\tBrahmin", "Brahmin"),
    ("Personal: Religion: Hindu, Caste: Brahmin", "Brahmin"),
    ("Personal: Religion: Hindu", "Hindu"),
    ("Personal: Nationality Indian", "Indian"),
    ("Personal: Father's Name Ram Lal", "Ram Lal"),
    ("Personal: Born 4 July 1996", "July"),
    ("Personal: Age 31", "31"),
]


@pytest.mark.parametrize(("row", "secret"), PRIVATE_ROWS)
def test_a_private_row_of_a_table_is_neither_sent_nor_a_skill(row: str, secret: str) -> None:
    text = without_personal_details(f"Asha Testperson\nSkills\nPython\n{row}")

    result = read(text, listed("Python", secret), skills=[block(3, 4)])

    assert values(result) == ["Python"]
    assert secret not in lines_sent(text, skills=[block(3, 4)])


def test_a_row_of_skills_between_bars_stays_whole() -> None:
    result = skills_of("Python | Go | Docker", listed("Python", "Go", "Docker"))

    assert values(result) == ["Python", "Go", "Docker"]
    assert result.dropped == ()


@pytest.mark.parametrize("between", [" | ", "\t"])
def test_only_the_private_part_of_a_row_is_withheld(between: str) -> None:
    row = between.join(["Python", "Religion: Hindu", "Go"])

    result = skills_of(row, listed("Python", "Hindu", "Go"))

    assert values(result) == ["Python", "Go"]
    assert drops(result) == [PRIVATE]


async def test_private_rows_of_a_word_table_read_from_a_file_are_not_sent() -> None:
    rows = [("Python", "Go"), ("Religion", "Hindu"), ("Visa status", "H1B")]
    body = paragraph("Asha Testperson") + paragraph("Skills")
    body += table(*([paragraph(left), paragraph(right)] for left, right in rows))

    text = without_personal_details((await read_resume(docx(body))).text)

    assert lines_sent(text) == "Python | Go"


@pytest.mark.parametrize(
    "body",
    [
        "Wok, Oven, Pan\nGrill, Stove",
        "Insurance, Social Security\nMedicare, Medicaid",
        "Ladle, pan\nSieve",
    ],
)
def test_an_entry_of_a_comma_list_is_no_private_label(body: str) -> None:
    names = body.replace("\n", ", ").split(", ")

    result = skills_of(body, listed(*names))

    assert values(result) == names
    assert result.dropped == ()


@pytest.mark.parametrize(
    ("body", "item", "parts"),
    [
        ("Soil: lime, peat\nWater: drip, mist", "peat Water", 1),
        ("Python, Go\nDocker, Helm", "Go Docker", 2),
    ],
)
def test_an_item_never_joins_two_rows(body: str, item: str, parts: int) -> None:
    others = [name for name in ("lime", "drip", "mist", "Python", "Helm") if name in body]

    result = skills_of(body, listed(*others, item))

    assert values(result) == others
    assert drops(result).count(NOT_READ) == parts


@pytest.mark.parametrize("separator", ["\u060c", "\u3001", " / "])
def test_parts_between_other_separators_are_counted(separator: str) -> None:
    result = skills_of(separator.join(["Python", "Go", "Rust"]), listed("Python"))

    assert drops(result) == [NOT_READ, NOT_READ]


def test_a_name_with_a_slash_that_an_item_covers_is_not_missing() -> None:
    result = skills_of("Cedar / larch, Yew", listed("Cedar / larch", "Yew"))

    assert result.dropped == ()


@pytest.mark.parametrize("heading", [[], ["Skills"]])
def test_a_long_list_is_sent_whole(heading: list[str]) -> None:
    names = [f"Tool{number}" for number in range(90)]
    text = "\n".join(["Asha Testperson", *heading, *names])

    result = read(text, listed(*names), skills=[block(2 + len(heading), 91 + len(heading))])

    assert values(result) == names


async def test_the_second_call_has_as_much_room_as_the_first(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    with model_server() as server:
        await extract_resume_facts(resume(LISTING), items_server(server, monkeypatch))

        rooms = [BODY.validate_python(sent.body).max_completion_tokens for sent in server.requests]

    assert rooms == [4096, 4096]


class Room(BaseModel):
    max_completion_tokens: int


BODY = TypeAdapter(Room)


def limited_once(server: ModelServer, wait: str, *, then: int = 200) -> None:
    server.later_statuses = [429, then]
    server.headers = [("retry-after", wait)]


@pytest.fixture
def waited(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(asking, "sleep", wait)
    return waits


async def test_a_short_limit_between_the_calls_is_waited_out_and_the_facts_are_kept(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, waited: list[float]
) -> None:
    with model_server() as server:
        configured = items_server(server, monkeypatch)
        limited_once(server, "20")

        result = await extract_resume_facts(resume(LISTING), configured)

        assert len(server.requests) == 3
    assert waited == [20]
    assert values(result) == ["Python"]


@pytest.mark.parametrize(
    ("limit", "waits"), [(("3600", 200), []), (("61", 200), []), (("20", 429), [20.0])]
)
async def test_a_long_or_repeated_limit_between_the_calls_is_raised(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    waited: list[float],
    limit: tuple[str, int],
    waits: list[float],
) -> None:
    wait, then = limit
    with model_server() as server:
        configured = items_server(server, monkeypatch)
        limited_once(server, wait, then=then)

        with pytest.raises(QuotaUsedUpError):
            await extract_resume_facts(resume(LISTING), configured)

    assert waited == waits


async def test_a_wait_that_the_deadline_has_no_room_for_is_not_taken(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, waited: list[float]
) -> None:
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("WORKDAY_DETAILS_SECONDS", "0")
    monkeypatch.setenv("SLOW_TASK_DEADLINE_SECONDS", "80")
    with model_server() as server:
        configured = items_server(server, monkeypatch)
        limited_once(server, "60")

        with pytest.raises(QuotaUsedUpError):
            await extract_resume_facts(resume(LISTING), configured)

    assert waited == []


@pytest.mark.parametrize("body", ["Pan | Steel", "Pan | Steel | Ssn"])
def test_pan_and_ssn_are_private_only_in_capitals(body: str) -> None:
    names = body.split(" | ")

    result = skills_of(body, listed(*names))

    assert values(result) == names


def test_an_item_does_not_run_on_into_a_line_that_begins_with_a_label() -> None:
    body = "Augers, billhooks, Tracked Access\nPlatform: cherry picker, scissor lift"

    result = skills_of(body, listed("Tracked Access Platform", "cherry picker", "scissor lift"))

    assert values(result) == ["cherry picker", "scissor lift"]


@pytest.mark.parametrize(
    ("body", "name"),
    [
        ("Research &\nDevelopment", "Research & Development"),
        ("HTML/\nCSS", "HTML/CSS"),
        ("HTML /\nCSS", "HTML / CSS"),
        ("HTML / CSS", "HTML / CSS"),
        ("CI/\nCD", "CI/CD"),
        ("TCP/\nIP", "TCP/IP"),
    ],
)
def test_a_line_that_ends_unfinished_runs_on_however_short(body: str, name: str) -> None:
    result = skills_of(body, listed(name))

    assert values(result) == [name]


def doubtful(result: CheckedResume) -> list[str]:
    return [fact.value for fact in result.skills if Doubt.MAY_BE_A_LABEL in fact.doubts]


@pytest.mark.parametrize(
    ("body", "label", "others"),
    [
        (
            "Tools & Equipment\tChainsaw, wood chipper\nFirst aid\tCPR",
            "Tools & Equipment",
            ["Chainsaw", "wood chipper", "CPR"],
        ),
        ("Frameworks and Libraries\tSpring, Ktor", "Frameworks and Libraries", ["Spring", "Ktor"]),
        ("Programming Languages: Go, Rust", "Programming Languages", ["Go", "Rust"]),
        ("Equipment and Software: lathes, CAD", "Equipment and Software", ["lathes", "CAD"]),
        ("Databases: MySQL, Redis", "Databases", ["MySQL", "Redis"]),
        ("Tools\tChisel, mallet", "Tools", ["Chisel", "mallet"]),
        ("Databases:\tMySQL, Redis", "Databases:", ["MySQL", "Redis"]),
        ("Skills: Tools: Chisel, mallet", "Tools", ["Chisel", "mallet"]),
        ("Tools & Equipment:Chainsaw, winch", "Tools & Equipment", ["Chainsaw", "winch"]),
        ("Tools & Equipment:\nChainsaw\nwinch", "Tools & Equipment", ["Chainsaw", "winch"]),
        ("Tools & Equipment\tChainsaw / winch", "Tools & Equipment", ["Chainsaw", "winch"]),
        ("Platforms\uff1aMEWP, scissor lift", "Platforms", ["MEWP", "scissor lift"]),
    ],
)
def test_a_label_of_words_that_are_no_skill_is_not_one(
    body: str, label: str, others: list[str]
) -> None:
    result = skills_of(body, listed(label, *others))

    assert values(result) == others
    assert drops(result) == [OTHER]


@pytest.mark.parametrize(
    ("body", "label", "others"),
    [
        ("Python: Django, Flask", "Python", ["Django", "Flask"]),
        ("Python: Django, Flask\nJava: Spring", "Python", ["Django", "Flask", "Spring"]),
        (
            "Welding\tMIG, TIG\nRigging\tslings, chains",
            "Welding",
            ["MIG", "TIG", "slings", "chains"],
        ),
        ("Soil\tlime dosing, mulching", "Soil", ["lime dosing", "mulching"]),
        ("Health & Safety: COSHH, asbestos", "Health & Safety", ["COSHH", "asbestos"]),
        ("HTML & CSS: Flexbox, Grid\nPython: Django", "HTML & CSS", ["Flexbox", "Grid", "Django"]),
        ("Health & Safety\tCOSHH, asbestos", "Health & Safety", ["COSHH", "asbestos"]),
        (
            "Health & Safety\tCOSHH, asbestos\nWiring\tdomestic, industrial",
            "Health & Safety",
            ["COSHH", "asbestos", "domestic", "industrial"],
        ),
        (
            "Planning and Assessment\tKS2, KS3\nPhonics\tblending, segmenting",
            "Planning and Assessment",
            ["KS2", "KS3", "blending", "segmenting"],
        ),
        (
            "Bookkeeping and Payroll\tSage\nVAT\tXero, QuickBooks",
            "Bookkeeping and Payroll",
            ["Sage", "Xero", "QuickBooks"],
        ),
        (
            "Wound care and dressing\tIV therapy, triage\nCannulation\tECG",
            "Wound care and dressing",
            ["IV therapy", "triage", "ECG"],
        ),
        ("Testing\tPython\tDocker, Helm", "Testing", ["Python", "Docker", "Helm"]),
        ("DevOps: Docker, Jenkins", "DevOps", ["Docker", "Jenkins"]),
        ("Java and Frameworks: Spring, Hibernate", "Java", ["Spring", "Hibernate"]),
        ("SQL & Databases: Postgres, MySQL", "SQL", ["Postgres", "MySQL"]),
        ("Python & Libraries\tpandas, numpy", "Python", ["pandas", "numpy"]),
        ("Tools & Equipment\tChainsaw, winch", "Tools", ["Chainsaw", "winch"]),
        ("Languages and Literacy: phonics, EAL", "Languages and Literacy", ["phonics", "EAL"]),
        (
            "Libraries and Archives: cataloguing, conservation",
            "Libraries and Archives",
            ["cataloguing", "conservation"],
        ),
        (
            "Tools and Equipment Maintenance: lathes, saws",
            "Tools and Equipment Maintenance",
            ["lathes", "saws"],
        ),
        (
            "Tools and Die Making: jigs, fixtures",
            "Tools and Die Making",
            ["jigs", "fixtures"],
        ),
        ("Plant & Tools\tWinch, saw", "Plant & Tools", ["Winch", "saw"]),
        ("Cloud: AWS, Azure", "Cloud", ["AWS", "Azure"]),
        ("Data\tcleaning, modelling", "Data", ["cleaning", "modelling"]),
        ("Web: HTML, CSS", "Web", ["HTML", "CSS"]),
        (
            "\u2022 Plant & Kit\tWinch\n\u2022 Soil\tlime, peat",
            "Plant & Kit",
            ["Winch", "lime", "peat"],
        ),
        ("Knives and Pans:boning, filleting", "Knives and Pans", ["boning", "filleting"]),
        (
            "\u5de5\u5177\uff1a\u96fb\u92f8\u3001\u7d5e\u8eca",
            "\u5de5\u5177",
            ["\u96fb\u92f8", "\u7d5e\u8eca"],
        ),
        ("Welding:\nMIG, TIG", "Welding", ["MIG", "TIG"]),
        ("Rigging\tslings / chains / hooks", "Rigging", ["slings", "chains", "hooks"]),
    ],
)
def test_a_label_that_may_be_a_skill_is_kept_and_marked(
    body: str, label: str, others: list[str]
) -> None:
    result = skills_of(body, listed(label, *others))

    assert values(result) == [label, *others]
    assert doubtful(result) == [label]


@pytest.mark.parametrize(
    "body",
    [
        "Python\tGo\tRust\nDocker\tHelm\tArgo",
        "Python, Go, Rust",
        "Oven: Rational\nGrill: Salamander",
        "Time and motion, Python\nDocker\tHelm",
        "Python\tGo\nOven: Rational, Combi",
        "Python, Go:",
        "Shifts 9:00, 17:00",
    ],
)
def test_a_name_that_heads_no_list_is_an_unmarked_skill(body: str) -> None:
    name = body.replace("\t", ",").replace(":", ",").replace("\n", ",").split(",")[0]

    result = skills_of(body, listed(name))

    assert values(result) == [name]
    assert doubtful(result) == []


def test_two_names_joined_in_one_cell_are_both_kept_and_marked() -> None:
    body = "HTML & CSS\tFlexbox, Grid\nPython\tDjango, Flask"
    names = ["HTML", "CSS", "Flexbox", "Grid", "Django", "Flask"]

    result = skills_of(body, listed(*names))

    assert values(result) == names
    assert doubtful(result) == ["HTML", "CSS"]


def test_a_level_beside_a_skill_does_not_drop_it() -> None:
    body = "Testing\tExpert, 6 years\nPython\tAdvanced, 4 years"

    result = skills_of(body, listed("Testing", "Python"))

    assert values(result) == ["Testing", "Python"]
    assert doubtful(result) == ["Testing", "Python"]


@pytest.mark.parametrize(
    ("body", "name", "kind"),
    [
        (
            "First Aid & CPR\tRed Cross, 2021\nFood Hygiene\tLevel 2, 2020",
            "First Aid & CPR",
            "certification",
        ),
        ("Platforms: AWS, Azure", "Platforms", "certification"),
        ("Languages: English, Hindi", "Languages", "spoken_language"),
    ],
)
def test_the_label_rule_never_drops_a_certificate_or_a_spoken_language(
    body: str, name: str, kind: str
) -> None:
    result = skills_of(body, listed(name, kind=kind))

    kept = (*result.certifications, *result.languages)
    assert [fact.value for fact in kept] == [name]


def test_a_label_named_again_as_an_item_is_that_item() -> None:
    body = "Python: Django, Flask\nScripting: Python, Bash"

    result = skills_of(body, listed("Python", "Django", "Flask", "Bash"))

    assert doubtful(result) == []
    assert result.skills[0].evidence.text == "Scripting: Python, Bash"


def test_what_a_colon_label_heads_is_counted_when_no_item_covers_it() -> None:
    result = skills_of("Python: Django, Flask", listed("Python", "Flask"))

    assert values(result) == ["Python", "Flask"]
    assert drops(result) == [NOT_READ]


SIDEBAR_SKILLS = [
    "Welding",
    "Hydrostatic Testing",
    "Confined Space Entry",
    "Rigging",
    "Heavy Plate Rolling",
]
BESIDE = "Kept the boiler house of a mid-sized works running well"


def wrapped_at(width: int, names: list[str]) -> list[str]:
    lines = [""]
    for word in ", ".join(names).split():
        if lines[-1] and len(lines[-1]) + 1 + len(word) > width:
            lines.append(word)
        else:
            lines[-1] = f"{lines[-1]} {word}".lstrip()
    return lines


@pytest.mark.parametrize("sidebar_first", [True, False], ids=["sidebar first", "main first"])
@pytest.mark.parametrize("side", [40, 400], ids=["left", "right"])
async def test_names_wrapped_in_a_sidebar_beside_wider_text_are_kept(
    side: int, sidebar_first: bool
) -> None:
    sidebar = lines_down(side, 700, "Skills", *wrapped_at(22, SIDEBAR_SKILLS))
    main = lines_down(220 if side == 40 else 40, 700, "Experience", *[BESIDE] * 6)
    parts = [sidebar, main] if sidebar_first else [main, sidebar]
    page = pdf(Page([Line(40, 750, "Asha Testperson"), *parts[0], *parts[1]]))

    text = (await read_resume(page)).text
    result = read(text, listed(*SIDEBAR_SKILLS))

    assert values(result) == SIDEBAR_SKILLS, text


@pytest.mark.parametrize("width", [29, 62, 90], ids=["sidebar", "two thirds", "full width"])
async def test_names_wrapped_at_any_column_width_are_kept(width: int) -> None:
    names = [f"Applied {kind} Engineering" for kind in ("Rail", "Marine", "Thermal", "Mining")]
    names = [*names, *SIDEBAR_SKILLS, *[f"{name} Operations" for name in names]]
    lines = wrapped_at(width, names)
    page = pdf(Page(lines_down(40, 760, "Asha Testperson", "Skills", *lines)))

    text = (await read_resume(page)).text
    result = read(text, listed(*names))

    assert values(result) == names, text
