import re
from collections.abc import Callable
from random import Random
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import ColumnElement, func, literal_column, select

from applywell.db.connection import Database
from applywell.db.models import JobBoardRecord, JobPostingRecord
from applywell.db.search_words import read_search_words, read_title_words, search_words
from applywell.db.skill_mentions import read_skill_mentions
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.skills import SkillMentions, SkillSearch, WordProof
from applywell.services.job_filter import equal_spellings
from applywell.services.skill_names import Vocabulary, shapes_around, texts_read_in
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
        "RDS",
        "TDD",
        "SAP",
        "Oracle",
        "EC2",
    ],
)
async def test_one_word_claims_nothing_from_a_posting_that_does_not_prove_it(
    database: Database, board_id: UUID, name: str
) -> None:
    await post(database, board_id, f"{name} and {name.lower()}s.", title=name)

    (skill,) = await searches(database, name)
    found = await mentions(database, name)

    assert skill.state == "searchable"
    assert skill.proof
    assert (found.postings, found.open_counts) == ({}, (0,))


@pytest.mark.parametrize("name", ["Cooking", "Support", "Teams", "Linear", "Data", "Project"])
async def test_a_word_no_posting_can_prove_stays_unproven(
    database: Database, board_id: UUID, name: str
) -> None:
    await post(database, board_id, f"Proficient in {name.lower()}. Strong {name.lower()} skills.")

    (skill,) = await searches(database, name)
    found = await mentions(database, name)

    assert (skill.state, skill.spellings, skill.proof) == ("unproven", (), None)
    assert (found.postings, found.open_counts) == ({}, (None,))


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Go", "Our stack: Python, Go, Java."),
        ("Go", "You write Go and Python."),
        ("Go", "Python or Go is what we run."),
        ("Go", "Tools: Spring Boot, Go."),
        ("Go", "Go / C++ services."),
        ("Go", "Python, Go or Rust. Spring Boot and Java or SQL elsewhere."),
        ("Go", "Proficiency in Go."),
        ("Go", "Two years of experience in Go. Then more."),
        ("Go", "Go programming for gardeners."),
        ("Go", "We need a Go developer."),
        ("go", "- PYTHON, GO"),
        ("Go (Programming Language)", "Written in Go."),
        ("Excel", "You are proficient in Excel."),
        ("Excel", "Excel skills are a must."),
        ("Excel (Advanced)", "Build the Excel spreadsheet."),
        ("Excel", "Reports in Excel and PowerPoint."),
        ("R", "Analysis in SQL or R."),
        ("C", "Firmware in C and C++."),
        ("React", "Screens in React with TypeScript elsewhere."),
        ("Spring", "Java, Spring."),
        ("Spark", "Spark jobs fed by Kafka."),
        ("LLM", "Ship an LLM product. AI first."),
        ("Large Language Model", "Tune each LLM with PyTorch."),
        ("LLM", "Large language models in production."),
        ("GCP", "Deploy to AWS or GCP."),
        ("GCP", "GCP projects managed with Terraform."),
        ("CRM", "Log each call in the CRM, we use Salesforce."),
        ("Cascading Style Sheets", "CSS for our HTML pages."),
        ("SAP", "Close the books in SAP, our ERP."),
        ("Cooking Oil Recycling", "Cooking oil recycling rounds."),
        ("C", "Java, C/C++."),
        ("C", "Proficient in C and C++."),
        ("C", "Firmware in C++, C and SQL."),
        ("React", "React Native apps, and React with TypeScript elsewhere."),
        ("React", "JavaScript, React."),
        ("Falconry", "Proficient in falconry."),
        ("Falconry", "Falconry skills and a calm voice."),
        ("Falconry", "Knowledge of falconry. Gloves given."),
    ],
)
async def test_a_posting_that_shows_a_word_means_the_skill_names_it(
    database: Database, board_id: UUID, name: str, text: str
) -> None:
    assert await is_named(database, board_id, name, text)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("Go", "Own the go to market plan for Python tools."),
        ("Go", "Python teams go further."),
        ("Go", "We use Python. Go and see."),
        ("Go", "Ask about Go\n\nPython is welcome."),
        ("Go", "Go, Rust"),
        ("Rust", "Go, Rust"),
        ("Excel", "You will excel at Python support."),
        ("React", "You react quickly to customers."),
        ("Express", "Express interest in Python."),
        ("Spark", "Spark joy in every Hadoop meeting."),
        ("Spring", "Start in the spring."),
        ("Spark", "Every story starts with a spark of ambition. Kafka pipelines."),
        ("Chef", "Cook beside our Python and chef teams."),
        ("C", "Java, C++"),
        ("C", "Proficient in C++"),
        ("C", "SQL, C-suite reporting"),
        ("C", "Python and C-level engagement"),
        ("C", "Objective-C, Kotlin"),
        ("C", "MVVM-C, Java"),
        ("C", "Objective-C and Kotlin"),
        ("C", "An Objective-C developer"),
        ("C", "Proficient in Objective-C."),
        ("React", "JavaScript, React Native"),
        ("React", "Proficient in React Native. We write TypeScript."),
        ("React", "TypeScript and HTML"),
        ("CSS", "TypeScript and HTML"),
        ("LLM", "We sell AI."),
        ("Express", "American Express, Java"),
        ("Express", "American Express skills"),
        ("Excel", "Know SQL and excel at teamwork."),
        ("Go", "A Python go-getter."),
        ("Retail", "Experience in retail operations."),
        ("Word", "We grow by word of mouth."),
        ("Access", "Access to Python courses."),
        ("LLM", "A JD or LLM is required. We sell AI."),
        ("LLM", "Juris Doctor; LLM preferred. Machine learning clients."),
        ("GCP", "Follow GCP in every clinical trial. Data sits on AWS."),
        ("GCP", "GCP and good clinical practice. Terraform is a bonus."),
        ("CRM", "Crew resource management (CRM) training. Salesforce helps."),
        ("SAP", "Draft the SAP (statistical analysis plan). ERP aside."),
        ("Oracle", "Partner of Oracle Red Bull Racing. SQL helps."),
        ("Airflow", "Thermal airflow models fed to Snowflake."),
        ("Falconry", "Proficiency is in falconry."),
        ("Go", "PYTHON; GO"),
        ("Falconry", "Support falconry skill development."),
        ("Falconry", "Python, falconry, Java."),
        ("Writing", "Proficiency in writing production code."),
        ("\ue000", "Proficient in many things. Knowledge of. Falconry skills."),
    ],
)
async def test_a_posting_that_does_not_show_a_word_means_the_skill_does_not_name_it(
    database: Database, board_id: UUID, name: str, text: str
) -> None:
    assert not await is_named(database, board_id, name, text)


async def test_a_posting_counts_once_for_a_skill_it_names_and_proves(
    database: Database, board_id: UUID
) -> None:
    both = await post(database, board_id, "A large language model (LLM) for our AI.")
    spelled = await post(database, board_id, "A large language model.")
    proven = await post(database, board_id, "An LLM for our AI.")
    await post(database, board_id, "An LLM from a law school.")
    await post(database, board_id, "An LLM for our AI.", closed=True)

    found = await mentions(database, "LLM", "Phlebotomy")

    assert found.postings == dict.fromkeys((both, spelled, proven), frozenset({0}))
    assert found.open_counts == (3, 0)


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
POSTGRES = said("postgresql", "postgre", "postgre sql")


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
        ("Cost Per Acquisition (CPA)", [said("cost per acquisition")]),
        ("Total Productive Maintenance (TPM)", [said("total productive maintenance")]),
        ("Power (BI)", [said("power bi")]),
        ("Care (Elderly)", [said("care elderly")]),
        ("Driving (HGV)", [said("driving hgv")]),
        ("Food (Hygiene)", [said("food hygiene")]),
        ("Studio (Visual)", [said("studio visual")]),
        ("Customer Service Representative (CSR)", [said("customer service representative")]),
        ("Python (Django)", [said("python"), said("django")]),
        ("Selenium (Testing)", [said("selenium")]),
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
        ("SQL (PostgreSQL, MySQL)", [SQL, POSTGRES, said("mysql")]),
        ("Java (Spring Boot)", [said("java"), said("spring boot", "springboot")]),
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
        ("CI/CD (Jenkins)", [said("ci cd", "cicd"), said("jenkin")]),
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
        ("Cloud - AWS", [AWS]),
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
        ("Amazon Web Services (AWS) Lambda", [AWS]),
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
        ("Go (Programming Language)", ["searchable"]),
        ("Excel (beginner to expert)", ["searchable"]),
        ("Welding; Triage", ["searchable", "searchable"]),
        ("GCP (Good Clinical Practice)", ["unproven"]),
        ("LLM (Master of Laws)", ["unproven"]),
        ("CRM (Crew Resource Management)", ["unproven"]),
        ("CRM - Crew Resource Management", ["unproven"]),
        ("Cooking, Python", ["unproven", "searchable"]),
    ],
)
async def test_a_name_that_shows_another_meaning_is_left_unproven(
    database: Database, name: str, states: list[str]
) -> None:
    skills = await searches(database, name)

    assert [skill.state for skill in skills] == states


async def test_a_word_the_tables_do_not_list_is_not_read_as_its_longer_name(
    database: Database, board_id: UUID
) -> None:
    await post(database, board_id, "We keep every electronic medical record.")
    named = await post(database, board_id, "Proficient in EMR.")

    found = await mentions(database, "EMR")

    assert found.postings == {named: frozenset({0})}


DISTINCTIVE = ["Langfuse", "pgvector", "Serverless", "Webhooks", "OAuth", "Pytest", "Backend"]


@pytest.mark.parametrize("name", DISTINCTIVE)
async def test_a_word_that_is_no_ordinary_one_counts_wherever_it_is_written(
    database: Database, board_id: UUID, name: str
) -> None:
    assert await is_named(database, board_id, name, f"We like {name}.")


@pytest.mark.parametrize(
    "name", ["Falconry", "Cerise", "Kafkaesque", "Onboarding", "Lifecycle", "Cpq", "Zzq"]
)
async def test_an_ordinary_or_a_short_word_still_needs_proof(
    database: Database, board_id: UUID, name: str
) -> None:
    assert not await is_named(database, board_id, name, f"We like {name}.")


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("Langfuse tracing", ["langfuse"]),
        ("Langfuse (tracing)", ["langfuse"]),
        ("Langfuse v3", ["langfuse"]),
        ("Langfuse monitoring and tracing", ["langfuse"]),
        ("Pytest framework", ["pytest"]),
        ("Apache Kafka", ["kafka"]),
        ("Amazon SageMaker", ["sagemaker"]),
        ("Java development", ["java"]),
        ("Ansible Tower CI/CD", ["ansible tower"]),
        ("SQL Server administration", ["sql server"]),
        ("Langfuse (Pgvector)", ["langfuse", "pgvector"]),
        ("Langfuse + Pgvector", ["langfuse", "pgvector"]),
        ("Langfuse/Pgvector integration", ["langfuse", "pgvector"]),
        ("Langfuse and Pgvector", ["langfuse", "pgvector"]),
        ("Python and Django development", ["python", "django"]),
        ("Langfuse for release reports", ["langfuse"]),
        ("SQL for analytics", ["sql"]),
        ("Snowflake data modeling", ["snowflake"]),
        ("GDPR with Langfuse", ["langfuse", "gdpr"]),
        ("Metrics with Grafana", ["grafana"]),
        ("Trivy/image scanning", ["trivy", "image scanning"]),
    ],
)
async def test_the_names_inside_a_longer_written_name_are_searched(
    database: Database, name: str, found: list[str]
) -> None:
    skills = await searches(database, name)

    words = [
        {" ".join(spelling) for spelling in skill.spellings}
        | {proof.word for proof in (skill.proof.words if skill.proof else ())}
        for skill in skills
    ]
    assert len(words) == len(found)
    assert all(any(spelling in said_of for said_of in words) for spelling in found)
    assert {skill.names for skill in skills} == {(name,)}


@pytest.mark.parametrize(
    "name",
    [
        "React Native",
        "React development",
        "Google Sheets",
        "Google Analytics",
        "Azure DevOps",
        "GitHub Copilot",
        "Human review",
        "Cost control",
        "API testing",
        "Unit testing",
        "AI agents",
        "Airflow pipelines",
        "Data pipelines",
        "Customer onboarding",
        "Prisma integration",
        "Employee lifecycle management",
    ],
)
async def test_no_other_thing_is_taken_from_inside_a_name(database: Database, name: str) -> None:
    (skill,) = await searches(database, name)

    async with database.unit_of_work() as session:
        (written,) = await read_search_words(session, [name])
    assert skill.spellings == (written,)


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("AWS (EC2, S3, Lambda)", ["amazon web service"]),
        ("AWS (EC2, S3)", ["amazon web service"]),
        ("AWS (S3, EC2, RDS, IAM)", ["amazon web service"]),
        ("AWS (EC2/S3)", ["amazon web service"]),
        ("AWS (EC2; S3)", ["amazon web service"]),
        ("AWS (EC2, S3", ["amazon web service"]),
        ("AWS (EC2 (Linux), S3)", ["amazon web service", "linux"]),
        ("AWS (EC2 and S3)", ["amazon web service"]),
        ("AWS (EC2) (Lambda)", ["amazon web service"]),
        ("AWS (EC2, S3), Azure", ["amazon web service", "microsoft azure"]),
        ("AWS - EC2, S3", ["amazon web service"]),
        ("Cloud: AWS (EC2, S3)", ["amazon web service"]),
        ("JavaScript (ES6, TypeScript)", ["js", "typescript"]),
        ("JavaScript - ES6, TypeScript", ["js", "typescript"]),
        ("JavaScript/TypeScript (ES6)", ["js", "typescript"]),
        ("Python (Django, Flask)", ["python", "django", "flask"]),
        ("Python (Django and Flask)", ["python", "django", "flask"]),
        ("Python (3.11)", ["python"]),
        ("1) Python (Django), 2) SQL", ["python", "django", "sql"]),
        ("Java 17 (LTS)", ["java"]),
        ("Kubernetes (EKS/GKE, Helm)", ["kubernete"]),
        ("Terraform (modules) / Ansible (roles)", ["terraform", "ansible"]),
        ("Docker [Compose, Swarm]", ["docker"]),
        ("TCP/IP (DNS, DHCP)", ["tcp ip"]),
        ("Tools: Jira (boards, sprints)", ["jira"]),
        ("Salesforce (Sales Cloud, Service Cloud)", ["salesforce"]),
        ("HubSpot (workflows/reports)", ["hubspot"]),
        ("Excel (VLOOKUP, pivot tables)", ["microsoft excel"]),
        ("MS Office (Word, Excel)", ["microsoft office"]),
        ("Photoshop (retouching, masking)", ["photoshop"]),
        ("SolidWorks (simulation and drawings)", ["solidwork"]),
        ("QuickBooks (payroll, invoicing)", ["quickbook", "payroll"]),
        ("GAAP (US, IFRS)", ["generally accepted accounting principle", "ifr"]),
        ("HIPAA (privacy, security)", ["hipaa"]),
        ("Phlebotomy (venipuncture, capillary)", ["phlebotomy"]),
        ("Welding (MIG, TIG)", ["welding"]),
        ("CNC (lathe/mill)", ["cnc"]),
        ("Kafka (Streams, Connect)", ["kafka"]),
        ("Snowflake (Snowpipe, dbt)", ["snowflake"]),
        ("Go (Gin, gRPC)", ["golang", "grpc"]),
        ("C++ (STL, Boost)", ["c plu plu"]),
        ("HTML5/CSS3 (Sass)", ["html", "css3"]),
        ("Six Sigma (Green Belt)", ["six sigma"]),
        ("Amazon Web Services (AWS)", ["amazon web service"]),
        ("Python and Django development", ["python", "django"]),
    ],
)
async def test_a_skill_written_with_its_details_is_still_searched(
    database: Database, name: str, kept: list[str]
) -> None:
    skills = await searches(database, name)

    searched = {" ".join(spelling) for skill in skills for spelling in skill.spellings}
    assert set(kept) <= searched


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("AWS (EC2 (Linux), S3)", [AWS, said("linux")]),
        ("AWS [Lambda 2, S3]", [AWS]),
        ("Python (Django), SQL", [said("python"), said("django"), SQL]),
    ],
)
async def test_what_brackets_hold_adds_only_the_names_in_it(
    database: Database, name: str, found: list[set[tuple[str, ...]]]
) -> None:
    skills = await searches(database, name)

    assert [set(skill.spellings) for skill in skills] == found


async def searched(database: Database, name: str) -> list[str]:
    """The first words each search of a written name looks for, sorted."""
    found: list[str] = []
    for skill in await searches(database, name):
        found += [" ".join(spelling) for spelling in skill.spellings[:1]]
        if skill.proof and not skill.spellings:
            found.append(skill.proof.words[0].word)
    return sorted(found)


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("Power BI (DAX, Power Query)", ["power bi"]),
        ("Power BI/Tableau", ["power bi", "tableau"]),
        ("Tableau, Power BI (advanced)", ["power bi", "tableau"]),
        ("Oracle (PL/SQL)", ["oracle", "sql"]),
        ("AWS: EC2, S3", ["amazon web service", "ec2", "s3"]),
        ("Google Analytics (GA4)", ["google analytic"]),
        ("Adobe Illustrator (vector artwork)", ["adobe illustrator"]),
        ("Adobe Photoshop: retouching", ["adobe photoshop", "retouching"]),
        ("Spring Boot (REST, JPA)", ["rest", "spring boot"]),
        ("Six Sigma (Green Belt)", ["six sigma"]),
        ("Microsoft Word (mail merge)", ["microsoft word"]),
        ("Machine Learning: regression", ["ml", "regression"]),
        ("Lean Manufacturing/Six Sigma", ["lean manufacturing", "six sigma"]),
        ("Project management (Agile, Scrum)", ["project management", "scrum"]),
        ("Customer service (Zendesk)", ["customer service", "zendesk"]),
        ("Frameworks (React Native)", ["react native"]),
        ("Power BI (desktop): DAX", ["dax", "power bi"]),
        ("Oracle database (PL/SQL)", ["oracle", "sql"]),
        ("Kubernetes environment (EKS)", ["kubernete"]),
        ("HVAC systems (ducts)", ["hvac"]),
        ("Project management skills (budgets)", ["project management"]),
        ("Salesforce system (reports)", ["salesforce"]),
        ("Power BI skills: DAX", ["dax", "power bi"]),
        ("ERP systems (SAP, NetSuite)", ["enterprise resource planning", "netsuite", "sap"]),
        ("CI/CD (Jenkins)", ["ci cd", "jenkin"]),
        ("Version control (Git)", ["git", "version control"]),
        ("JavaScript frameworks (React)", ["js", "reactj"]),
        ("AWS (region: Ohio)", ["amazon web service"]),
        ("AWS (EC2: Linux)", ["amazon web service", "linux"]),
        ("A/B testing/Tableau", ["tableau"]),
        ("Jira/project tools", ["jira"]),
        ("Excel/financial analysis", ["financial analysi"]),
        ("SQL databases (MySQL)", ["mysql", "sql"]),
        ("Lifeguarding: pools", ["lifeguarding", "pool"]),
        ("Full stack: Django", ["django", "fullstack"]),
        ("User experience: Figma", ["figma", "ux"]),
        ("AI tools (chat)", ["ai"]),
        ("Langfuse skills (evals)", ["langfuse"]),
        ("Python and tools: Jira", ["jira", "python"]),
        ("Tools and Python: Jira", ["jira", "python"]),
        ("Good Manufacturing Practice (GMP)", ["good manufacturing practice"]),
        ("Market research (R)", ["market research"]),
        ("Driving licence (B, C)", ["driving licence"]),
        ("Languages (C, R)", ["c", "r"]),
        ("Sales training (SPIN)", ["sale training"]),
        ("Technical training (CNC)", ["cnc", "technical training"]),
        ("Mother/baby care (postnatal)", ["baby care", "mother"]),
        ("Special education (SEN)", ["special education"]),
        ("Frontend/Backend: React", ["backend", "frontend", "reactj"]),
        ("A/B testing: Jira", ["a b testing", "jira"]),
        ("Full stack/Django: Jira", ["django", "fullstack", "jira"]),
        ("Core Python skills and other tools: Jira", ["core python", "jira"]),
    ],
)
async def test_a_skill_of_ordinary_words_is_found_with_its_details(
    database: Database, name: str, found: list[str]
) -> None:
    assert await searched(database, name) == found


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("Tools: Jira, Confluence", ["confluence", "jira"]),
        ("Cloud: AWS, Azure", ["amazon web service", "microsoft azure"]),
        ("Cloud (AWS, Azure)", ["amazon web service", "microsoft azure"]),
        ("Languages (Python, Java)", ["java", "python"]),
        ("Programming languages: C++, Go", ["c plu plu", "golang"]),
        ("Databases: MySQL", ["mysql"]),
        ("Soft skills (communication)", ["communication"]),
        ("Tools (main): Jira", ["jira"]),
        ("Experienced in: Jira", ["jira"]),
        ("Soft skills (communication), Python (Django)", ["communication", "django", "python"]),
        ("Familiar with (Python)", ["python"]),
        ("Additional Information: Jira", ["jira"]),
        ("Professional Development: Jira", ["jira"]),
        ("Working Hours: Jira", ["jira"]),
        ("Cloud Providers: AWS", ["amazon web service"]),
        ("Cloud Services: AWS", ["amazon web service"]),
        ("Languages Spoken: Python", ["python"]),
        ("Key technical skills: Jira", ["jira"]),
        ("Other relevant experience: Jira", ["jira"]),
        ("Teams (Microsoft)", ["microsoft"]),
        ("Design: Figma", ["figma"]),
        ("Advanced: Python", ["python"]),
        ("Advanced (Python)", ["python"]),
        ("Qualifications (Diploma)", ["diploma"]),
        ("Education (BSc)", ["bsc"]),
        ("Skills & Tools: Jira", ["jira"]),
        ("Tools & technologies: Docker", ["docker"]),
        ("Certifications & Training: Jira", ["jira"]),
        ("Frameworks and Libraries: Django", ["django"]),
        ("Tools, Technologies & Platforms: Docker", ["docker"]),
        ("Languages, Tools and Frameworks: Python", ["python"]),
        ("Software and Systems (SAP)", ["sap"]),
        ("Sales/Marketing: Jira", ["jira"]),
        ("Duties and Responsibilities: Jira", ["jira"]),
        ("Training and Development (Jira)", ["jira"]),
        ("Education / Training: Jira", ["jira"]),
        ("Relevant training: Jira", ["jira"]),
        ("Professional training: Jira", ["jira"]),
        ("Key responsibilities: Jira", ["jira"]),
        ("Products & services: Jira", ["jira"]),
        ("Tools/Tech: Jira", ["jira"]),
        ("Jira, Soft skills (communication)", ["communication", "jira"]),
    ],
)
async def test_a_label_is_no_skill_of_its_own(
    database: Database, name: str, found: list[str]
) -> None:
    assert await searched(database, name) == found


@pytest.mark.parametrize(
    "name",
    [
        "A/B testing",
        "Profit/loss statements",
        "Client/server architecture",
        "Nursing (ICU, ER)",
        "Access (queries, forms)",
    ],
)
async def test_a_name_that_holds_no_name_stays_whole(database: Database, name: str) -> None:
    async with database.unit_of_work() as session:
        (written,) = await read_search_words(session, [name])

    assert await searched(database, name) == [" ".join(written)]


@pytest.mark.parametrize(
    ("name", "text", "counts"),
    [
        ("Spanish (native)", "You are proficient in Spanish.", True),
        ("Spanish (native)", "Spanish native speakers welcome.", True),
        ("Spanish (native)", "We opened a Spanish office.", False),
        ("Leadership (team of 10)", "You are proficient in leadership.", True),
        ("Access (queries)", "You are proficient in Access.", True),
        ("Access (queries)", "Access to free lunch.", False),
        ("Power (BI)", "Reports are built in Power BI.", True),
        ("Power (BI)", "We power the grid.", False),
        ("Oracle (PL/SQL)", "Oracle leads our funding round.", False),
        ("Oracle (PL/SQL)", "You are proficient in Oracle.", True),
        ("Excel (VLOOKUP)", "We excel at what we do.", False),
        ("Word (formatting)", "Spread the word.", False),
    ],
)
async def test_an_ordinary_word_with_details_needs_the_proof_it_needs_alone(
    database: Database, board_id: UUID, name: str, text: str, counts: bool
) -> None:
    assert await is_named(database, board_id, name, text) is counts


def test_no_written_name_stops_the_reading_of_skills() -> None:
    table = skill_spellings()
    around = shapes_around(table.general, table.vendors)
    pieces = (
        ("AWS", "Oracle", "Excel", "Tools", "skills", "cloud", "data", "native", "v2", "2024")
        + ("(", ")", "[", "]", ":", ": ", ",", ", ", "/", ";", "|", " - ", " and ", "-", "&")
        + (" ",) * 6
    )

    def words(text: str) -> WordSet:
        return tuple(re.findall(r"[a-z0-9]+", text.lower()))

    known = {text: words(text) for text in (*table.known, *table.headings)}
    random = Random(0)  # noqa: S311
    for _ in range(20_000):
        name = "".join(random.choices(pieces, k=random.randint(1, 16)))
        vocabulary = Vocabulary(
            words=known | {text: words(text) for text in texts_read_in(name, around)},
            group_of={},
            known=frozenset(map(words, table.known)),
            around=around,
            ordinary=frozenset(),
            listed=frozenset({"oracle", "excel"}),
            unprovable=frozenset(table.unprovable),
            headings=frozenset(map(words, table.headings)),
            joining=frozenset(map(words, table.wording.joined)),
            titles=frozenset(map(words, table.titles)),
        )

        assert vocabulary.meanings(name)


async def test_a_name_the_tables_hold_is_still_searched_with_details(database: Database) -> None:
    table = skill_spellings()
    groups = (*equal_spellings().group, *table.group)
    spellings = (spelling for group in groups for spelling in group.spellings)
    names = dict.fromkeys((*table.known, *(row.word for row in table.listed), *spellings))
    written = [form for name in names for form in (name, f"{name} (zzq)", f"{name}: zzq")]

    skills = await searches(database, *written)

    for name in names:
        of_name = [skill for skill in skills if name in skill.names]
        assert all({f"{name} (zzq)", f"{name}: zzq"} <= set(skill.names) for skill in of_name), name


@pytest.mark.parametrize("name", ["AWS EC2", "AWS S3", "JavaScript ES6"])
async def test_the_number_that_ends_a_word_is_not_taken_off_as_a_version(
    database: Database, name: str
) -> None:
    (skill,) = await searches(database, name)

    async with database.unit_of_work() as session:
        (written,) = await read_search_words(session, [name])
    assert skill.spellings == (written,)


@pytest.mark.parametrize("name", ["Cost Per Acquisition (CPA)", "Power (BI)"])
async def test_initials_in_brackets_are_not_read_as_another_skill(
    database: Database, name: str
) -> None:
    assert len(await searches(database, name)) == 1


async def test_an_employer_does_not_name_a_skill_by_its_own_name(database: Database) -> None:
    own = await add_board(database, "langfuse", "Langfuse, Inc.")
    other = await add_board(database, "example-mill", "Example Mill")
    alone = await post(database, own, "Join Langfuse today.")
    proven = await post(database, own, "You are proficient in Langfuse.")
    listed = await post(database, own, "We use Python and Langfuse.")
    elsewhere = await post(database, other, "We like Langfuse.")

    found = await mentions(database, "Langfuse")

    assert set(found.postings) == {proven, listed, elsewhere}
    assert alone not in found.postings
    assert found.open_counts == (3,)


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        ("Proficient on the Langfuse Platform.", True),
        ("Experience with Langfuse or similar tools.", True),
        ("Familiarity using the Langfuse console is a bonus.", True),
        ("Proficiency on Langfuse is expected.", True),
        ("You are familiar with Langfuse already.", True),
        ("Get familiar with the Langfuse Console by watching this clip.", False),
        ("Get familiar with Langfuse in your first week.", False),
        ("Enjoy a first-rate experience on the Langfuse platform.", False),
        ("Experience at Langfuse is what you will gain.", False),
        ("Your experience of Langfuse starts here.", False),
    ],
)
async def test_an_employer_asking_for_its_own_product_counts(
    database: Database, text: str, counts: bool
) -> None:
    own = await add_board(database, "langfuse", "Langfuse")
    job_id = await post(database, own, text)

    found = await mentions(database, "Langfuse")

    assert (job_id in found.postings) is counts


async def test_the_company_of_a_posting_counts_where_its_board_names_none(
    database: Database,
) -> None:
    unnamed = await add_board(database, "example-board")
    job_id = await post(database, unnamed, "Join Langfuse today.")
    async with database.unit_of_work() as session:
        record = await session.get_one(JobPostingRecord, job_id)
        record.company = "Langfuse"

    found = await mentions(database, "Langfuse")

    assert found.open_counts == (0,)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("LinkedIn", "Follow us on LinkedIn."),
        ("GDPR", "See our GDPR candidate privacy notice."),
    ],
)
async def test_a_word_postings_repeat_about_themselves_needs_proof(
    database: Database, board_id: UUID, name: str, text: str
) -> None:
    assert not await is_named(database, board_id, name, text)


@pytest.mark.parametrize(
    ("name", "text", "counts"),
    [
        ("GDPR", "Familiarity with GDPR and local rules.", True),
        ("GDPR", "Sound knowledge of the GDPR across our markets.", True),
        ("ServiceNow", "Experience with ServiceNow or similar.", True),
        ("LinkedIn", "Experience using LinkedIn Recruiter daily.", True),
        ("ITAR", "Expertise in ITAR controls.", True),
        ("Reddit", "A scientific understanding of Reddit.", False),
        ("Twilio", "Teams build with us, including Twilio and others.", False),
        ("GDPR", "We follow privacy rules such as GDPR closely.", False),
        ("LinkedIn", "Get familiar with LinkedIn by watching this clip.", False),
        ("Airbnb", "A world-class experience on Airbnb.", False),
    ],
)
async def test_a_repeated_word_counts_where_a_posting_asks_for_it(
    database: Database, board_id: UUID, name: str, text: str, counts: bool
) -> None:
    assert await is_named(database, board_id, name, text) is counts


@pytest.mark.parametrize(
    ("text", "counts"),
    [
        ("We sell to Deutsche Telekom.", False),
        ("Fließend Englisch. We sell to Deutsche Telekom.", False),
        ("Fluent Deutsch is needed.", True),
    ],
)
async def test_a_telephone_company_is_not_a_language(
    database: Database, board_id: UUID, text: str, counts: bool
) -> None:
    assert await is_named(database, board_id, "Deutsch", text) is counts


async def test_an_employer_still_names_the_other_spellings_of_its_skill(
    database: Database,
) -> None:
    own = await add_board(database, "postgres", "Postgres")
    named = await post(database, own, "We run PostgreSQL.")

    found = await mentions(database, "Postgres")

    assert set(found.postings) == {named}


@pytest.mark.parametrize(
    ("listed", "unprovable", "unmistakable"),
    [((), (), True), (("zzqrow",), (), False), ((), ("zzqrow",), False)],
)
def test_a_row_in_the_tables_wins_over_the_rule_for_distinctive_words(
    listed: tuple[str, ...], unprovable: tuple[str, ...], unmistakable: bool
) -> None:
    vocabulary = Vocabulary(
        words={},
        group_of={},
        known=frozenset(),
        around=(),
        ordinary=frozenset(),
        listed=frozenset(listed),
        unprovable=frozenset(unprovable),
        headings=frozenset(),
        joining=frozenset(),
        titles=frozenset(),
    )

    assert vocabulary.is_unmistakable(("zzqrow",)) is unmistakable


async def test_a_listed_word_also_finds_the_longer_name_of_its_skill(
    database: Database, board_id: UUID
) -> None:
    assert await is_named(database, board_id, "Go", "Services written in Golang.")


@pytest.mark.parametrize("joint", [" and ", " with ", " + "])
async def test_names_joined_by_words_count_towards_what_one_name_may_list(
    database: Database, joint: str
) -> None:
    longest = joint.join(f"skill{number}" for number in range(51))

    (refused,) = await searches(database, longest)

    assert refused.state == "unreadable"


async def test_one_name_listing_more_than_any_line_of_skills_is_unreadable(
    database: Database,
) -> None:
    longest = ", ".join(f"skill{number}" for number in range(50))

    read = await searches(database, longest)
    (refused,) = await searches(database, f"{longest}, one more")

    assert len(read) == 50
    assert (refused.state, refused.spellings, refused.proof) == ("unreadable", (), None)


@pytest.mark.parametrize("word", ["o'brien", "o\\brien"])
async def test_a_word_holding_a_sign_of_the_query_language_is_searched_as_text(
    database: Database, board_id: UUID, word: str
) -> None:
    job_id = await post(database, board_id, "Proficient in O Brien.")
    (skill,) = await searches(database, "Falconry")
    assert skill.proof
    proof = skill.proof.model_copy(update={"words": (WordProof(word=word),)})

    async with database.unit_of_work() as session:
        found = await read_skill_mentions(session, [skill.model_copy(update={"proof": proof})])

    assert found.postings == {job_id: frozenset({0})}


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
    assert "alconry" not in repr(await searches(database, "Falconry"))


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
    async with database.unit_of_work() as session:
        single = await read_search_words(
            session, [*(row.word for row in table.listed), *table.unprovable]
        )
        phrases = await read_search_words(
            session,
            [
                *(phrase for _, listed in table.wording for phrase in listed),
                *(phrase for row in table.listed for phrase in (*row.company, *row.unless)),
            ],
        )
    async with database.unit_of_work() as session:
        beside = await read_search_words(
            session,
            [
                word
                for row in table.listed
                for word in (*row.not_right_after, *row.not_right_before)
            ],
        )
    async with database.unit_of_work() as session:
        terms = await read_search_words(session, (*table.vendors, *table.ordinary))
        general = await read_search_words(session, table.general)
    async with database.unit_of_work() as session:
        headings = await read_search_words(session, table.headings)
    assert all(headings)
    async with database.unit_of_work() as session:
        repeated = await read_search_words(session, table.repeated)
        asking = await read_search_words(
            session,
            [
                *table.asking,
                *table.linking,
                *table.asking_repeated,
                *table.asking_employer,
            ],
        )
    assert all(len(words) == 1 for words in repeated)
    assert len(repeated) == len(set(repeated))
    assert not set(repeated) & set(known)
    assert not set(repeated) & set(single)
    assert all(asking)
    assert all(len(words) == 1 for words in terms)
    assert all(general)
    assert all(len(words) == 1 for words in beside)
    assert all(len(words) == 1 for words in single)
    assert len(single) == len(set(single))
    assert not set(single) & set(known)
    assert all(phrases)
    assert not any(" " in word for word in table.known)
    assert all(known)
    assert len(known) == len(set(known))
    proven = set(known)
    assert all(
        any(len(words) > 1 or words in proven for words in group)
        for group in read[len(equal_spellings().group) :]
    )
