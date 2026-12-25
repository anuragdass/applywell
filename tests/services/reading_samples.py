"""An invented person's resume, as files, as a faithful model's answer and as stored."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from applywell.db.connection import Database
from applywell.db.models import ResumeRecord
from applywell.schemas.resume_facts import CheckedResume
from applywell.services.resumes import keep_resume
from tests.services.resume_facts.claims import entry, names, stated
from tests.services.resume_text.files import Page, docx, lines_down, paragraph, pdf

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
FILES = {
    "pdf": pdf(Page(lines_down(50, 780, *LINES))),
    "docx": docx("".join(paragraph(line) for line in LINES)),
}


class StoredReading(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    failure: str | None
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
    columns = [
        getattr(ResumeRecord, name)
        for name in StoredReading.model_fields
        if name != "seconds_until_due"
    ]
    async with database.unit_of_work() as session:
        result = await session.execute(
            select(*columns, until_due.label("seconds_until_due")).where(
                ResumeRecord.id == resume_id
            )
        )
        return StoredReading.model_validate(result.one())
