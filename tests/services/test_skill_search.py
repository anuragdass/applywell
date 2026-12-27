from collections.abc import Callable
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import ColumnElement, func, literal_column, select

from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.db.search_words import read_search_words, read_title_words, search_words
from applywell.db.skill_mentions import read_skill_mentions
from applywell.schemas.skills import SkillMentions, SkillSearch
from applywell.services.job_filter import equal_spellings
from applywell.services.skill_search import read_skill_searches, skill_spellings
from tests.services.test_open_jobs import SEEN, add_board


@pytest.fixture
async def board_id(database: Database) -> UUID:
    return await add_board(database, "example-orchard", "Example Orchard")


async def post(
    database: Database,
    board_id: UUID,
    description: str,
    *,
    title: str = "Gardener",
    closed: bool = False,
) -> UUID:
    async with database.unit_of_work() as session:
        record = JobPostingRecord(
            id=uuid4(),
            board_id=board_id,
            external_id=str(uuid4()),
            title=title,
            locations=[],
            description=description,
            url="https://jobs.example.com/1",
            first_seen_at=SEEN,
            last_seen_at=SEEN,
            closed_at=SEEN if closed else None,
        )
        session.add(record)
        return record.id


async def searches(database: Database, *names: str) -> tuple[SkillSearch, ...]:
    async with database.unit_of_work() as session:
        return await read_skill_searches(session, names)


async def mentions(
    database: Database, *names: str, among: tuple[ColumnElement[bool], ...] = ()
) -> SkillMentions:
    async with database.unit_of_work() as session:
        skills = await read_skill_searches(session, names)
        return await read_skill_mentions(session, skills, among)


async def is_named(database: Database, board_id: UUID, name: str, text: str) -> bool:
    job_id = await post(database, board_id, text)
    return job_id in (await mentions(database, name)).postings


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Python", "We use Python/Django daily."),
        ("Django", "We use Python/Django daily."),
        ("Google Cloud", "Cloud work (AWS, Google Cloud) is welcome."),
        ("Machine Learning", "You build ML systems."),
        ("ML", "You know machine learning."),
        ("AWS", "Runs on Amazon Web Services."),
        ("CI/CD", "You own CI/CD."),
        ("CI/CD", "You own our CICD pipelines."),
        ("Machine Learning", "Deep knowledge of machine\nlearning."),
        ("Machine Learning", "Machine-Learning at scale."),
        ("Machine Learning", "- Machine Learning\n- Statistics"),
        ("PostgreSQL", "Postgres tuning"),
        ("Postgres", "PostgreSQL tuning"),
        ("K8s", "Kubernetes operators"),
        ("JavaScript", "Strong JS."),
        ("JavaScript", "Strong Java Script."),
        ("Amazon Web Services (AWS)", "Runs on AWS."),
        ("SQL", "Structured Query Language reports."),
        ("C/C++", "Firmware in C++11."),
        ("Golang", "Services written in Golang."),
        ("ReactJS", "Interfaces in React.js."),
        ("React JS", "Interfaces in ReactJS."),
        ("Node.js", "A NodeJS service."),
        ("NodeJS", "A Node.js service."),
        ("Next.js", "Next.js pages."),
        ("Vue.js", "Vue.js components."),
        ("C++", "Modern C++17 is not needed, C++ is."),
        ("C++", "Embedded C/C++."),
        ("C++", "You know C plus plus."),
        ("C#", "Services in C#."),
        ("F#", "We write F#."),
        (".NET", "An ASP.NET service."),
        (".NET", "Dot Net developers."),
        ("R&D", "Join our research and development team."),
        ("A/B testing", "You run A/B tests and A/B testing."),
        ("Internet of Things", "Devices for the Internet of Things."),
        ("Microsoft Excel", "Advanced MS Excel."),
        ("Spring Boot", "Java with Spring Boot."),
        ("REST API", "Design REST APIs."),
        ("Food Safety", "Food safety checks."),
        ("SAP S/4HANA", "You run SAP S/4HANA."),
        ("Oracle Database", "Tuning Oracle databases."),
        ("E-mail Marketing", "You run email marketing."),
        ("Email Marketing", "You run e-mail marketing."),
        ("Forklift licence", "A forklift license is required."),
        ("GAAP", "Books under US GAAP."),
        ("Phlebotomy", "Phlebotomy on arrival."),
        ("Registered Nurse", "RN, night shift."),
        ("Café Management", "cafe management experience"),
        ("Cafe\u0301 Management", "Café management experience"),
        ("हिंदी अनुवाद", "हमें हिंदी अनुवाद चाहिए।"),
        ("Internet\u200b of Things", "internet of things"),
    ],
)
async def test_a_posting_that_names_a_skill_is_found(
    database: Database, board_id: UUID, name: str, text: str
) -> None:
    assert await is_named(database, board_id, name, text)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Java", "Modern JavaScript."),
        ("Java", "Modern Java Script."),
        ("SQL", "We run MySQL and PostgreSQL."),
        ("SQL", "A NoSQL store, a No-SQL store and a No SQL store."),
        ("JavaScript", "A Node.js service with index.js."),
        ("ReactJS", "A React Native app."),
        ("Java", "Read https://jobs.example.com/java/openings for more."),
        (".NET", "Write to us at www.example.net today."),
        (".NET", "Write to people@example.net today."),
        ("Machine Learning", "Draw 5 ml, or 10ml, from the vial."),
        ("Machine Learning", "You fix the machine. Learning never stops."),
        ("Machine Learning", "You love your machine; learning too."),
        ("Machine Learning", "You clean the machine\n\nLearning budget"),
        ("Machine Learning", "- Repair each machine\n- Learning budget"),
        ("Machine Learning", "• Repair each machine • Learning budget"),
        ("Machine Learning", "The machine is for learning."),
        ("Food Safety", "We sell food\n\nSafety first."),
        ("Accounting", "You are accounting for every part."),
        ("CPP", "A CPP (Certified Protection Professional) is required."),
        ("C++", "A CPP (Certified Payroll Professional) is required."),
        ("GCP (Good Clinical Practice)", "GCP (Good Clinical Practice) on Google Cloud."),
        ("हिंदी अनुवाद", "हिंद अनुवाद"),
    ],
)
async def test_a_posting_that_only_looks_like_it_names_a_skill_is_not_found(
    database: Database, board_id: UUID, name: str, text: str
) -> None:
    assert not await is_named(database, board_id, name, text)


async def test_a_title_names_a_skill_but_no_phrase_runs_from_it_into_the_description(
    database: Database, board_id: UUID
) -> None:
    job_id = await post(database, board_id, "Care matters.", title="Python Patient")

    found = await mentions(database, "Python", "Patient Care")

    assert found.postings == {job_id: frozenset({0})}
    assert found.open_counts == (1, 0)


@pytest.mark.parametrize(
    "name",
    [
        "Go",
        "R",
        "C",
        "Excel",
        "Spring",
        "React",
        "Express",
        "Access",
        "Teams",
        "Word",
        "Rust",
        "Swift",
        "Spark",
        "Vue",
        "REST",
        "Chef",
        "Sales",
        "HR",
        "Node",
        "Driving",
        "Typing",
        "Care",
        "Delivery",
        "Shipping",
        "CAD",
        "SOC",
        "EMR",
        "Airflow",
        "Workday",
        "Accounting",
        "CPP",
        "CRM",
        "ERP",
        "GCP",
        "Illustrator",
        "LLM",
        "PLC",
        "NLP",
        "GMP",
        "CSS",
        "Backend",
        "RDS",
        "TDD",
        "Asana",
        "SAP",
        "Oracle",
        "EC2",
    ],
)
async def test_one_word_that_the_tables_do_not_vouch_for_claims_nothing(
    database: Database, board_id: UUID, name: str
) -> None:
    await post(database, board_id, f"{name} and {name.lower()}s.", title=name)

    (skill,) = await searches(database, name)
    found = await mentions(database, name)

    assert (skill.state, skill.spellings) == ("unproven", ())
    assert (found.postings, found.open_counts) == ({}, (None,))


async def test_names_for_one_skill_are_searched_once_and_keep_every_way_they_were_written(
    database: Database,
) -> None:
    skills = await searches(
        database, "Postgres", "Go", "PostgreSQL", "Golang", "postgres", "Postgres", "Excel",
        "MS Excel",
    )  # fmt: skip

    assert [(it.names, it.state) for it in skills] == [
        (("Postgres", "PostgreSQL", "postgres"), "searchable"),
        (("Go", "Golang"), "searchable"),
        (("Excel", "MS Excel"), "searchable"),
    ]
    assert ("go",) not in skills[1].spellings
    assert ("excel",) not in skills[2].spellings


def said(*names: str) -> set[tuple[str, ...]]:
    return {tuple(name.split()) for name in names}


EXCEL = said("microsoft excel", "ms excel", "advanced excel")
HTML = said("html", "html5", "hypertext markup language")
CSS = said("css3", "cascading style sheet")
SQL = said("sql", "structured query language")
AWS = said("amazon web service", "aws")


@pytest.mark.parametrize(
    ("name", "spellings"),
    [
        ("Python (Programming Language)", [said("python")]),
        ("Amazon Web Services (AWS)", [AWS]),
        ("AWS (Amazon Web Services)", [AWS]),
        ("Amazon Web Services (AWS) (Advanced)", [AWS]),
        (
            "Search Engine Optimization (SEO)",
            [said("search engine optimization", "search engine optimisation", "seo")],
        ),
        ("Kubernetes (K8s)", [said("kubernete", "k8s")]),
        ("Microsoft Excel (advanced)", [EXCEL]),
        ("Advanced Excel", [EXCEL]),
        ("Advanced MS Excel", [EXCEL]),
        (
            "Microsoft Office Suite",
            [said("microsoft office", "ms office", "microsoft office suite", "ms office suite")],
        ),
        ("Go (Golang)", [said("golang")]),
        ("Golang (Go)", [said("golang")]),
        ("Key Performance Indicators (KPIs)", [said("key performance indicator", "kpi")]),
        ("KPIs (Key Performance Indicators)", [said("kpi", "key performance indicator")]),
        ("Internet of Things (IoT)", [said("internet of thing", "iot")]),
        ("HR (Human Resources)", [said("human resource")]),
        ("FP&A", [said("financial planning and analysi", "fp and a")]),
        ("M&A", [said("merger and acquisition", "m and a")]),
        ("Cost Per Acquisition (CPA)", [said("cost per acquisition cpa")]),
        ("Total Productive Maintenance (TPM)", [said("total productive maintenance tpm")]),
        ("Power (BI)", [said("power bi")]),
        ("Care (Elderly)", [said("care elderly")]),
        ("Driving (HGV)", [said("driving hgv")]),
        ("Food (Hygiene)", [said("food hygiene")]),
        ("Studio (Visual)", [said("studio visual")]),
        ("Customer Service Representative (CSR)", [said("customer service representative")]),
        ("Python (Django)", [said("python")]),
        ("Selenium (Testing)", [said("selenium testing")]),
        ("(Python)", [said("python")]),
        ("Python 3", [said("python")]),
        ("Python3", [said("python")]),
        ("Python 3.11", [said("python")]),
        ("Java 17", [said("java")]),
        ("C++ 17", [said("c plu plu")]),
        ("C++", [said("c plu plu")]),
        ("HTML5", [HTML]),
        ("HTML 5", [HTML]),
        ("Advanced Java", [said("java")]),
        ("Java - Advanced", [said("java")]),
        ("Python Programming", [said("python")]),
        ("Cascading Style Sheets (CSS)", [CSS]),
        ("CSS (Cascading Style Sheets)", [CSS]),
        ("SQL (PostgreSQL, MySQL)", [SQL]),
        ("Java (Spring Boot)", [said("java")]),
        ("AWS - Lambda", [AWS]),
        ("UI/UX", [said("ui", "user interface"), said("ux", "user experience")]),
        ("SQL (Structured Query Language)", [SQL]),
        ("SQL (Programming Language)", [SQL]),
        ("Python, Django", [said("python"), said("django")]),
        ("Welding; Triage Nursing", [said("welding"), said("triage nursing")]),
        ("Welding | Python", [said("welding"), said("python")]),
        ("\u25cf Python", [said("python")]),
        ("Python \u2022", [said("python")]),
        ("Python \u25cf Django", [said("python"), said("django")]),
        ("Skills: Welding", [said("welding")]),
        ("SQL; NoSQL", [SQL, said("nosql")]),
        ("Java 17 / Python 3", [said("java"), said("python")]),
        ("CI/CD", [said("ci cd", "cicd")]),
        ("A/B testing", [said("a b testing")]),
        ("TCP/IP", [said("tcp ip")]),
        ("PL/SQL", [said("pl sql", "plsql")]),
        ("Health, Safety and Environment", [said("health safety and environment")]),
        ("Sales, Project Management", [said("sale project management")]),
        ("1. Welding", [said("welding")]),
        ("2) Python", [said("python")]),
        ("\u2022 1. Welding", [said("welding")]),
        ("SQL Server 2019", [said("sql server")]),
        ("Python 2020", [said("python")]),
        ("Form 1040", [said("form 1040")]),
        ("Cloud - AWS", [said("cloud aws")]),
        ("Web 3", [said("web 3")]),
        ("ISO 9001", [said("iso 9001")]),
        ("Microsoft 365", [said("microsoft 365")]),
        ("Level 2 Food Hygiene", [said("level 2 food hygiene")]),
        ("Basic Life Support", [said("basic life support")]),
        ("Advanced Falconry", [said("advanced falconry")]),
        ("R Programming", [said("r programming")]),
        ("English Language", [said("english language")]),
        ("Office 365", [said("office 365")]),
        ("R 4.2", [said("r 4 2")]),
        ("ISO 9001:2015", [said("iso 9001 2015")]),
        ("Amazon Web Services (AWS) Lambda", [said("amazon web service aws lambda")]),
    ],
)
async def test_a_name_as_a_resume_writes_it_is_searched_for_what_it_means(
    database: Database, name: str, spellings: list[set[tuple[str, ...]]]
) -> None:
    skills = await searches(database, name)

    assert [set(skill.spellings) for skill in skills] == spellings
    assert {skill.names for skill in skills} == {(name,)}


@pytest.mark.parametrize(
    ("name", "states"),
    [
        ("Go (Programming Language)", ["unproven"]),
        ("Go Programming", ["unproven"]),
        ("Excel (Advanced)", ["unproven"]),
        ("Excel - Advanced", ["unproven"]),
        ("Excel (beginner to expert)", ["unproven"]),
        ("CSR", ["unproven"]),
        ("Spark (Advanced)", ["unproven"]),
        ("Welding; Triage", ["searchable", "unproven"]),
        ("GCP (Good Clinical Practice)", ["unproven"]),
        ("LLM (Master of Laws)", ["unproven"]),
        ("CRM (Crew Resource Management)", ["unproven"]),
        ("CRM - Crew Resource Management", ["unproven"]),
        ("Sales, Marketing", ["unproven", "unproven"]),
        ("Sales/Marketing", ["unproven", "unproven"]),
        ("HTML/CSS", ["searchable", "unproven"]),
        ("C/C++", ["unproven", "searchable"]),
        ("Python, Falconry", ["searchable", "unproven"]),
        ("Python, Machine Learning", ["searchable", "searchable"]),
    ],
)
async def test_an_unproven_word_stays_unproven_however_it_is_written(
    database: Database, name: str, states: list[str]
) -> None:
    skills = await searches(database, name)

    assert [skill.state for skill in skills] == states


async def test_one_skill_from_several_written_names_is_searched_once(database: Database) -> None:
    skills = await searches(database, "HTML/CSS", "HTML5", "CSS (Advanced)", "Python 3", "Python")

    assert [it.names for it in skills] == [
        ("HTML/CSS", "HTML5"),
        ("HTML/CSS", "CSS (Advanced)"),
        ("Python 3", "Python"),
    ]


@pytest.mark.parametrize(
    "name",
    [
        "\u02bc",
        "()",
        "a" * 100,
        "\ufdfa" * 100,
        "x " * 50,
        "& | ! : * ' \\ ( ) <->",
        "basic " * 5 + "x" + "()" * 34,
    ],
)
async def test_a_name_of_any_shape_is_searched_without_an_error(
    database: Database, board_id: UUID, name: str
) -> None:
    await post(database, board_id, "Grow things.")

    found = await mentions(database, name)

    assert found.postings == {}


@pytest.mark.parametrize("name", ["\u02bc", "()", "\u2022", "|", "; \u25cf |"])
async def test_a_name_with_nothing_to_search_for_is_unreadable(
    database: Database, name: str
) -> None:
    (skill,) = await searches(database, name)

    assert (skill.state, skill.spellings) == ("unreadable", ())


async def test_signs_that_mean_something_in_a_search_are_taken_as_text(
    database: Database, board_id: UUID
) -> None:
    job_id = await post(database, board_id, "Cats and dogs.")

    found = await mentions(database, "cats & !dogs", "!cats & birds", "cats:* & birds")

    assert found.postings == {job_id: frozenset({0})}


async def test_how_many_name_a_skill_counts_every_open_posting_whatever_is_asked_about(
    database: Database, board_id: UUID
) -> None:
    other_board = await add_board(database, "example-mill", "Example Mill")
    here = await post(database, board_id, "Welding and phlebotomy.")
    await post(database, other_board, "Welding.")
    await post(database, board_id, "Welding.", closed=True)
    await post(database, board_id, "")

    found = await mentions(
        database, "Welding", "Phlebotomy", "Carpentry", among=(JobBoardRecord.id == board_id,)
    )

    assert found.postings == {here: frozenset({0, 1})}
    assert found.open_counts == (2, 1, 0)


async def test_no_skills_ask_nothing(database: Database, board_id: UUID) -> None:
    await post(database, board_id, "Welding.")

    assert await searches(database) == ()
    assert await mentions(database) == SkillMentions(postings={}, open_counts=())


async def test_skill_names_are_not_shown_by_repr(database: Database) -> None:
    skills = await searches(database, "Phlebotomy")

    assert "hlebotomy" not in repr(skills)


@pytest.mark.parametrize(
    "build",
    [
        lambda: SkillSearch(names=("Phlebotomy",), state="searchable"),
        lambda: SkillMentions.model_validate({"postings": "Phlebotomy", "open_counts": ()}),
    ],
)
def test_a_refused_skill_search_does_not_show_what_it_was_given(
    build: Callable[[], object],
) -> None:
    with pytest.raises(ValidationError) as refused:
        build()

    assert "hlebotomy" not in str(refused.value)


async def test_a_post_far_longer_than_a_search_holds_is_stored_and_searched_from_its_start(
    database: Database, board_id: UUID
) -> None:
    words = " ".join(f"शब्द{number}" for number in range(60_000))
    long_word = "b" * 5000
    start = await post(database, board_id, f"Welding. {long_word} {words} phlebotomy")

    found = await mentions(database, "Welding", "Phlebotomy")

    assert found.postings == {start: frozenset({0})}


async def test_past_the_last_position_a_word_is_still_found_and_a_phrase_is_not(
    database: Database, board_id: UUID
) -> None:
    job_id = await post(database, board_id, "a " * 17_000 + "patient care and welding")

    found = await mentions(database, "Welding", "Patient Care")

    assert found.postings == {job_id: frozenset({0})}


async def test_a_title_keeps_its_own_word_for_the_language_a_post_spells_out(
    database: Database,
) -> None:
    async with database.unit_of_work() as session:
        (title,) = await read_title_words(session, ["C++ Developer"])
        (searched,) = await read_search_words(session, ["C++ Developer"])

    assert title == ("cpp", "developer")
    assert searched == ("c", "plu", "plu", "developer")


async def test_stored_search_words_are_those_the_current_rule_gives(
    database: Database, board_id: UUID
) -> None:
    await post(database, board_id, "Node.js, No-SQL.\n\n• 5 ml; R&D", title="C++/C# & .NET")

    async with database.unit_of_work() as session:
        rebuilt = func.to_tsvector(
            literal_column("'simple'::regconfig"),
            search_words(JobPostingRecord.title + "\n\n" + JobPostingRecord.description),
        )
        stored, expected = (
            await session.execute(select(JobPostingRecord.search_vector, rebuilt))
        ).one()

    assert stored == expected
    assert "nodej" in stored


async def test_every_entry_of_the_tables_is_a_spelling_of_one_skill(database: Database) -> None:
    table = skill_spellings()
    groups = [group.spellings for group in (*equal_spellings().group, *table.group)]
    async with database.unit_of_work() as session:
        read = [set(await read_search_words(session, spellings)) for spellings in groups]
        known = await read_search_words(session, table.known)

    every = [words for group in read for words in group]
    assert len(every) == len(set(every))
    assert all(every)
    assert not any(" " in word for word in table.known)
    assert all(known)
    assert len(known) == len(set(known))
    proven = set(known)
    assert all(
        any(len(words) > 1 or words in proven for words in group)
        for group in read[len(equal_spellings().group) :]
    )
