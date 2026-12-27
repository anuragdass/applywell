"""An invented person's resume, as files, as a faithful model's answer and as stored."""

from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from applywell.db.connection import Database
from applywell.db.models import ResumeRecord
from applywell.schemas.resume_facts import CheckedResume
from applywell.services.resumes import keep_resume
from tests.conftest import database_time
from tests.services.resume_facts.claims import entry, names, stated
from tests.services.resume_text.files import Page, docx, lines_down, paragraph, pdf

LONGEST_STRETCH = 1.1
LONGEST_WAIT_SECONDS = 3600
FILE_STEM = "my-invented-cv"
LINES = (
    "Asha Testperson",
    "asha.testperson@example.com",
    "Date of birth: 12/03/1990",
    "Gardener at Orchard Works",
    "2019 - 2022",
    "Skills: Pruning, Grafting",
)
PRIVATE_WORDS = (FILE_STEM, "Asha", "Testperson", "asha.testperson", "Orchard", "Pruning")
ANSWER: dict[str, object] = {
    "full_name": stated("Asha Testperson", 1),
    "email": stated("asha.testperson@example.com", 2),
    "experience": [entry(4, 5, 4, employer="Orchard Works", title="Gardener", dates="2019 - 2022")],
    "skills": [names(6, "Pruning", "Grafting")],
}
ITEMS = ("Pruning", "Grafting")
FILES = {
    "pdf": pdf(Page(lines_down(50, 780, *LINES))),
    "docx": docx("".join(paragraph(line) for line in LINES)),
}


class StoredReading(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    failure: str | None
    asked_at: datetime
    unfinished_claims: int
    next_reading_at: datetime | None
    leased_until: datetime | None
    read_at: datetime | None
    extracted_text: str | None
    facts: CheckedResume | None
    seconds_until_due: float | None


async def upload(database: Database, account_id: UUID, kind: str = "pdf") -> UUID:
    kept = await keep_resume(account_id, f"{FILE_STEM}.{kind}", FILES[kind], database=database)
    return kept.id


async def stored_reading(database: Database, resume_id: UUID) -> StoredReading:
    until_due = func.extract("epoch", ResumeRecord.next_reading_at - func.clock_timestamp())
    computed = {
        "asked_at": func.uuid_extract_timestamp(ResumeRecord.id),
        "seconds_until_due": until_due,
    }
    columns = [
        computed[name].label(name) if name in computed else getattr(ResumeRecord, name)
        for name in StoredReading.model_fields
    ]
    async with database.unit_of_work() as session:
        result = await session.execute(select(*columns).where(ResumeRecord.id == resume_id))
        return StoredReading.model_validate(result.one())


async def assert_due_in(
    database: Database, resume_id: UUID, seconds: float, attempts_spent: int, *, since: datetime
) -> None:
    """since is the database's time before the wait was set: exact on a slow machine too."""
    stored = await stored_reading(database, resume_id)
    now = await database_time(database)
    assert (stored.failure, stored.leased_until, stored.read_at) == (None, None, None)
    assert stored.unfinished_claims == attempts_spent
    assert stored.next_reading_at is not None
    longest = seconds
    if attempts_spent == 0:
        # A wait without a spent attempt is as long as the reading has been pending, which grows.
        age = (now - stored.asked_at).total_seconds()
        longest = max(seconds, min(age, LONGEST_WAIT_SECONDS))
    assert stored.next_reading_at - since >= timedelta(seconds=seconds)
    assert stored.next_reading_at - now <= timedelta(seconds=longest * LONGEST_STRETCH)
