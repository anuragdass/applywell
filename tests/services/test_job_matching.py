from uuid import UUID

import pytest
from sqlalchemy import select

from applywell.db.connection import Database
from applywell.db.models import JobPostingRecord
from applywell.db.search_words import title_words
from applywell.schemas.open_jobs import JobView, OpenJobsPage
from applywell.schemas.profile import JobPreferences
from applywell.services import open_jobs
from applywell.services.job_decisions import decide_on_job
from applywell.services.job_filter import equal_spellings
from applywell.services.open_jobs import InvalidCursorError, read_open_jobs
from applywell.services.profile import save_job_preferences
from tests.services.test_open_jobs import (
    TODAY,
    Job,
    add_board,
    add_job,
    choose,
    days_before,
    decide,
    titles,
)


def wanting(*roles: str, avoid: tuple[str, ...] = ()) -> JobPreferences:
    return JobPreferences(
        roles=roles,
        workplaces=frozenset({"onsite"}),
        open_to_relocation=False,
        companies_to_avoid=avoid,
    )


async def prefer(database: Database, account_id: UUID, preferences: JobPreferences) -> None:
    await save_job_preferences(account_id, preferences, database=database)


async def add_titles(database: Database, *job_titles: str) -> list[UUID]:
    board_id = await add_board(database, "example-orchard", "Example Orchard")
    return [
        await add_job(database, board_id, title, Job(published=days_before(age)))
        for age, title in enumerate(job_titles)
    ]


async def listed(
    database: Database, account_id: UUID, view: JobView = "matching", cursor: str | None = None
) -> OpenJobsPage:
    return await read_open_jobs(
        account_id, view=view, cursor=cursor, today=TODAY, database=database
    )


@pytest.fixture
async def seeker(database: Database, account_id: UUID) -> UUID:
    await choose(database, account_id, "us")
    return account_id


@pytest.mark.parametrize(
    ("role", "title"),
    [
        ("AI Engineer", "Senior AI Engineer"),
        ("AI Engineer", "Engineer, Applied AI"),
        ("AI Engineer", "Software Engineer (AI)"),
        ("AI Engineer", "Artificial Intelligence Developer"),
        ("Backend Engineer", "Back-End Engineer"),
        ("Backend Engineer", "Backend/Platform Engineer"),
        ("Back end developer", "Sr. Backend Engineer [Remote]"),
        ("Front-end Developer", "Frontend Engineers"),
        ("Full Stack Developer", "Fullstack Engineer 🚀"),
        ("ML Engineer", "Machine Learning Engineer"),
        ("Machine Learning Engineer", "Engineer II, ML"),
        ("Senior Accountant", "Sr Accountant"),
        ("Software Engineer", "Software Developer"),
        ("Software Engineer", "Developer, Software Tools"),
        ("SDE", "Software Development Engineer"),
        ("Registered Nurse", "RN - Night Shift"),
        ("RN", "Registered Nurses, Intensive Care"),
        ("HR Manager", "Human Resources Manager"),
        ("Nurse", "Travel Nurses"),
        ("Delivery Driver", "Delivery Drivers (Weekends)"),
        ("Pharmacy", "Pharmacies Supervisor"),
        ("Sandwich Maker", "Maker of Sandwiches"),
        ("C++ Developer", "Senior C++ Engineer"),
        ("C# Developer", "Developer C#/.NET"),
        (".NET Developer", "Senior .NET Developer"),
        (".NET Developer", "Dot Net Developer"),
        ("R Programmer", "Statistical Programmer (R)"),
        ("R&D Manager", "Manager, Research and Development"),
        ("Node.js Developer", "NodeJS Developer"),
        ("Sales and Marketing Lead", "Sales & Marketing Lead"),
        ("Cafe Manager", "Café Manager"),
        ("Développeur", "DEVELOPPEUR SENIOR"),
        ("शिक्षक", "प्राथमिक शिक्षक"),
        ("हिंदी अनुवादक", "अनुवादक (हिंदी)"),
        ("UX Designer", "UI/UX Designer"),
        ("Chef", "Chef\u00a0de\u200b Partie"),
        ("IT Support", "IT Support Technician"),
        ("C# Developer", "Senior C# Engineer"),
        ("React Developer", "React Engineer"),
        ("Node.js Developer", "Node.js Engineer"),
        ("PHP Developer", "PHP Engineer"),
        ("DevOps Engineer", "Dev Ops Developer"),
        ("Scala Engineer", "Scala Developer II"),
        ("Python Developer", "Python Engineer, Sales Platform"),
        ("AI Engineer", "AI Developer, Business Tools"),
        ("Business Intelligence Developer", "Business Intelligence Engineer"),
        ("Registered Nurse", "R.N., Night Shift"),
        ("AI Engineer", "A.I. Engineer"),
        ("IT Manager", "Manager (I.T.)"),
        ("GenAI Engineer", "Gen AI Engineer"),
        ("GenAI Engineer", "Generative AI Engineer"),
        ("Generative AI Engineer", "GenAI Developer"),
        ("Housekeeper", "House Keeper"),
        ("Care Giver", "Caregiver"),
        ("Babysitter", "Baby Sitter"),
        ("CNA", "Certified Nursing Assistant"),
        ("Golang Developer", "Go Engineer"),
        ("React.js Developer", "ReactJS Developer"),
        ("Art Teacher", "Arts Teacher"),
        ("Bus Driver", "Driver - Buses"),
        ("App Developer", "Apps Developer"),
        ("Platform Engineer", "Developer, Platform"),
        ("Tools Engineer", "Developer - Tools Team"),
        ("Support Engineer", "Developer (Support)"),
        ("Platform Engineer", "Developer Platform Engineer"),
    ],
)
async def test_a_title_that_fits_the_role_is_listed(
    database: Database, seeker: UUID, role: str, title: str
) -> None:
    await add_titles(database, title)
    await prefer(database, seeker, wanting(role))

    assert titles(await listed(database, seeker)) == [title]


@pytest.mark.parametrize(
    ("role", "title"),
    [
        ("AI Engineer", "Maintenance Engineer"),
        ("AI Engineer", "Aid Worker"),
        ("AI Engineer", "AI Researcher"),
        ("Senior AI Engineer", "AI Engineer"),
        ("Sales Engineer", "Sales Developer"),
        ("Real Estate Developer", "Real Estate Engineer"),
        ("C++ Developer", "C Developer"),
        ("C# Developer", "C++ Developer"),
        (".NET Developer", "Net Developer"),
        ("R Programmer", "R&D Programmer"),
        ("Go Developer", "Go-To-Market Developer"),
        ("Java Developer", "JavaScript Developer"),
        ("IT Support", "Support Worker"),
        ("Nurse", "Nursery Assistant"),
        ("शिक्षक", "शिक्षा सलाहकार"),
        ("The", "Theatre Technician"),
        ("Baker", "🥖"),
        ("Baker", "面包师"),
        ("Baker' | !Cook:* <->", "Cook"),
        ('"Baker" or Cook', "Baker"),
        ("Sales Engineer", "Software Developer"),
        ("Business Developer", "Business Engineer"),
        ("Property Developer", "Property Engineer"),
        ("Project Engineer", "Project Developer"),
        ("Curriculum Developer", "Curriculum Engineer"),
        ("Developer", "Network Engineer"),
        ("Senior Engineer", "Senior Business Developer"),
        ("Senior Engineer", "Senior Real Estate Developer"),
        ("Lead Developer", "Lead Sales Engineer"),
        ("AI Engineer", "AI Business Developer"),
        ("AI Engineer", "Business Developers, AI Products"),
        ("Cloud Developer", "Cloud Sales Engineer"),
        ("News Editor", "New Store Editor"),
        ("Platform Engineer", "Product Manager, Developer Platform"),
        ("Product Engineer", "Product Designer, Developer Tools"),
        ("Support Engineer", "Developer Support Manager"),
        ("Security Engineer", "Developer Advocate, Security"),
        ("Marketing Engineer", "Developers Marketing Lead"),
        ("Tools Engineer", "Developer-Tools Writer"),
        ("Sales Engineer", "Software Developer, Sales Tools"),
    ],
)
async def test_a_title_that_does_not_fit_is_left_out_of_the_roles_view_only(
    database: Database, seeker: UUID, role: str, title: str
) -> None:
    await add_titles(database, title)
    await prefer(database, seeker, wanting(role))

    page = await listed(database, seeker)
    every = await listed(database, seeker, "all")

    assert (page.jobs, page.total, page.view) == ((), 0, "matching")
    assert (titles(every), every.total, every.view) == ([title], 1, "all")


async def test_any_one_of_very_many_roles_is_enough(database: Database, seeker: UUID) -> None:
    await add_titles(database, "Welder", "Senior Software Engineer", "Florist", "Glazier")
    roles = [f"Senior Full Stack Machine Learning Software Engineer {n}" for n in range(8)]
    await prefer(database, seeker, wanting(*roles, "Welder", "Florist"))

    page = await listed(database, seeker)

    assert (titles(page), page.total) == (["Welder", "Florist"], 2)


@pytest.mark.parametrize(
    ("avoided", "company", "hidden"),
    [
        ("Meta", "Meta", True),
        ("meta", "META, Inc.", True),
        ("Meta", "Metabase", False),
        ("Metabase", "Meta", False),
        ("Acme", "Acme Pvt. Ltd.", True),
        ("Acme Private Limited", "ACME", True),
        ("Acme LLC", "Acme, L.L.C.", True),
        ("Societe Generale", "Société Générale", True),
        ("Johnson and Johnson", "Johnson & Johnson", True),
        ("McDonalds", "McDonald\u2019s Corp", True),
        ("Orchard", "Example Orchard", False),
        ("Limited", "Acme Limited", False),
        ("Tiffany", "Tiffany & Co.", True),
        ("Tiffany & Co.", "Tiffany", True),
        ("JPMorgan Chase", "JPMorgan Chase & Co.", True),
        ("JPMorgan Chase & Co", "JPMorgan Chase", True),
        ("Ford Motor", "Ford Motor Company", True),
        ("Ford Motor Co", "Ford Motor Company", True),
        ("Ford Motor Company", "Ford Motor", True),
        ("Acme", "Acme Pvt.Ltd.", True),
        ("Acme Pvt.Ltd.", "Acme", True),
        ("Acme", "Acme Co.,Ltd.", True),
        ("Acme", "Acme L.P.", True),
        ("Acme L.P.", "Acme", True),
        ("Acme", "Acme L.L.C.", True),
        ("EON", "E.ON", True),
        ("E.ON", "EON", True),
        ("Co", "Co", True),
        ("Co", "Acme Co", False),
        ("CoLab", "Co.Lab", True),
        ("Co.Lab", "CoLab", True),
        ("Acme", "Acme (P) Ltd.", True),
        ("Acme", "Acme P. Ltd.", True),
        ("Acme", "Acme P Ltd", True),
        ("Acme", "Acme P.Ltd.", True),
        ("Acme", "Acme (P.) Limited", True),
        ("Acme", "Acme (Pvt.) Ltd.", True),
        ("Acme", "Acme Pte.Ltd.", True),
        ("Acme (P) Ltd", "Acme", True),
        ("Plan", "Plan P", False),
        ("Acme", "Acme P Inc", False),
    ],
)
async def test_a_company_to_avoid_is_matched_by_its_whole_name(
    database: Database, seeker: UUID, avoided: str, company: str, hidden: bool
) -> None:
    board_id = await add_board(database, "board", company)
    await add_job(database, board_id, "Gardener")
    nameless = await add_board(database, "nameless")
    await add_job(database, nameless, "Gardener", Job(company=company, seen=days_before(1)))
    await prefer(database, seeker, wanting("Gardener", avoid=(avoided,)))

    for view in ("matching", "all"):
        page = await listed(database, seeker, view)

        assert page.total == len(page.jobs) == (0 if hidden else 2)
        assert page.companies_avoided


async def test_a_job_without_a_known_company_stays(database: Database, seeker: UUID) -> None:
    nameless = await add_board(database, "nameless")
    await add_job(database, nameless, "Gardener")
    await prefer(database, seeker, wanting("Gardener", avoid=("Meta",)))

    assert titles(await listed(database, seeker)) == ["Gardener"]


async def test_an_avoided_name_with_nothing_to_compare_hides_no_job(
    database: Database, seeker: UUID
) -> None:
    nameless = await add_board(database, "nameless")
    await add_job(database, nameless, "Gardener")
    await prefer(database, seeker, wanting("Gardener", avoid=("\u02bc",)))

    page = await listed(database, seeker)

    assert (titles(page), page.companies_avoided) == (["Gardener"], False)


@pytest.mark.parametrize("role", ["\u02bc", "\u3005"])
async def test_a_role_with_no_words_fits_no_job(
    database: Database, seeker: UUID, role: str
) -> None:
    await add_titles(database, "Gardener")
    await prefer(database, seeker, wanting(role))

    page = await listed(database, seeker)

    assert (page.jobs, page.total) == ((), 0)


async def test_without_preferences_every_job_is_listed(database: Database, seeker: UUID) -> None:
    await add_titles(database, "Gardener", "Baker")

    page = await listed(database, seeker)

    assert titles(page) == ["Gardener", "Baker"]
    assert (page.view, page.preferences_saved, page.companies_avoided) == ("all", False, False)


async def test_pages_stay_right_across_views_changes_and_choices(
    database: Database, seeker: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(open_jobs, "OPEN_JOBS_PAGE_SIZE", 2)
    job_ids = await add_titles(
        database, "Baker 1", "Cooper 2", "Baker 3", "Cooper 4", "Baker 5", "Baker 6"
    )
    await prefer(database, seeker, wanting("Baker"))

    first = await listed(database, seeker)
    second = await listed(database, seeker, cursor=first.next_cursor)
    with pytest.raises(InvalidCursorError):
        await listed(database, seeker, "all", first.next_cursor)

    assert (titles(first), titles(second)) == (["Baker 1", "Baker 3"], ["Baker 5", "Baker 6"])
    assert (first.total, second.total, second.next_cursor) == (4, 4, None)

    await prefer(database, seeker, wanting("Cooper"))
    after_the_change = await listed(database, seeker, cursor=first.next_cursor)

    assert (titles(after_the_change), after_the_change.total) == (["Cooper 4"], 2)

    await decide(database, seeker, job_ids[1], "skip")
    assert titles(await listed(database, seeker)) == ["Cooper 4"]
    await decide_on_job(seeker, job_ids[1], "undo", database=database)
    assert titles(await listed(database, seeker)) == ["Cooper 2", "Cooper 4"]


async def test_stored_words_are_those_the_current_rule_gives(
    database: Database, seeker: UUID
) -> None:
    spelled = [spelling for group in equal_spellings().group for spelling in group.spellings]
    await add_titles(database, "Sr. C++/C# & .NET Caches — R&D (Go-to-Market) Coaches", *spelled)

    async with database.unit_of_work() as session:
        rows = await session.execute(
            select(JobPostingRecord.title_words, title_words(JobPostingRecord.title))
        )
        words = rows.all()

    assert len(words) == len(spelled) + 1
    assert [row for row in words if row[0] != row[1] or not row[0]] == []
    assert [
        "sr",
        "cpp",
        "csharp",
        "and",
        "dotnet",
        "cach",
        "rnd",
        "gtm",
        "coach",
    ] in [stored for stored, _ in words]
