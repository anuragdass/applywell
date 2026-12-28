from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from applywell.schemas.resume_facts import CheckedResume, DoubtedFact, Evidence
from applywell.schemas.stored_resumes import (
    FILE_NAME_MAX_LENGTH,
    NewResume,
    ResumeFile,
    ResumeReading,
    ResumeState,
    ResumeSummary,
)

SECRET = "Secretsmith"


def stored_name(name: str) -> str:
    return NewResume(format="docx", file_name=name, content=b"content").file_name


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("Jane Doe - CV (final).docx", "Jane Doe - CV (final).docx"),
        ("Lebenslauf Jürgen 履歴書.pdf", "Lebenslauf Jürgen 履歴書.pdf"),
        ("/home/jane/cv.docx", "cv.docx"),
        ("C:\\Users\\Jane\\cv.docx", "cv.docx"),
        ("../../etc/passwd", "passwd"),
        ("  cv.docx  ", "cv.docx"),
        ("c\x00v\r\n\x1b.docx", "cv.docx"),
        ("cv\u202excod.\u202c\u2067\u200f.exe", "cvxcod..exe"),
        ("cv\ud800\u2028.docx", "cv.docx"),
    ],
)
def test_a_file_name_is_reduced_to_a_safe_name(given: str, kept: str) -> None:
    assert stored_name(given) == kept


@pytest.mark.parametrize(
    "given", ["", "   ", ".", "..", "folder/", "\x00\x01", "\u202e", "\u200b\u200d"]
)
def test_a_name_with_nothing_left_gets_a_plain_one(given: str) -> None:
    assert stored_name(given) == "resume.docx"


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("a" * 300 + ".docx", "a" * (FILE_NAME_MAX_LENGTH - 5) + ".docx"),
        ("a" * 300, "a" * FILE_NAME_MAX_LENGTH),
        ("cv." + "b" * 300, "cv." + "b" * (FILE_NAME_MAX_LENGTH - 3)),
    ],
    ids=["keeps the extension", "no extension", "not an extension"],
)
def test_a_long_name_is_shortened(given: str, kept: str) -> None:
    assert stored_name(given) == kept


def resume_facts(skill: str) -> CheckedResume:
    return CheckedResume(
        full_name=None,
        email=None,
        phone=None,
        residence=None,
        links=(),
        experience=(),
        education=(),
        skills=(DoubtedFact(value=skill, evidence=Evidence(text=skill, start=0, end=len(skill))),),
        certifications=(),
        languages=(),
        instructions_found=False,
        dropped=(),
    )


def test_a_repr_shows_nothing_of_the_resume() -> None:
    reading = ResumeReading(text=SECRET, facts=resume_facts(SECRET))
    models = (
        NewResume(format="pdf", file_name=f"{SECRET}.pdf", content=SECRET.encode()),
        ResumeFile(format="pdf", file_name=f"{SECRET}.pdf", content=SECRET.encode()),
        ResumeSummary(
            id=uuid4(),
            file_name=f"{SECRET}.pdf",
            format="pdf",
            size_bytes=1,
            uploaded_at=datetime.now(UTC),
            state=ResumeState.WAITING,
            failure=None,
        ),
    )

    for model in models:
        assert SECRET not in repr(model)
    assert repr(reading) == "ResumeReading()"


@pytest.mark.parametrize(
    ("model", "given"),
    [
        (NewResume, {"format": SECRET, "file_name": "cv", "content": b"content"}),
        (NewResume, {"format": "pdf", "file_name": [SECRET], "content": [SECRET]}),
        (ResumeFile, {"format": "pdf", "file_name": "cv", "content": [SECRET]}),
        (ResumeReading, {"text": [SECRET], "facts": SECRET}),
        (ResumeSummary, {"file_name": [SECRET]}),
    ],
)
def test_a_validation_error_quotes_no_part_of_the_resume(
    model: type[BaseModel], given: dict[str, object]
) -> None:
    with pytest.raises(ValidationError) as refused:
        model.model_validate(given)

    assert SECRET not in str(refused.value)


def test_a_wrong_format_is_refused_even_without_a_name() -> None:
    with pytest.raises(ValidationError, match="format"):
        NewResume.model_validate({"format": "odt", "file_name": "", "content": b"content"})


@pytest.mark.parametrize("unstorable", ["\x00", "\ud800"])
@pytest.mark.parametrize("where", ["text", "facts"])
def test_a_reading_that_the_database_cannot_hold_is_refused(where: str, unstorable: str) -> None:
    spoiled = f"{SECRET}{unstorable}"
    text, skill = (spoiled, SECRET) if where == "text" else (SECRET, spoiled)

    with pytest.raises(ValidationError) as refused:
        ResumeReading(text=text, facts=resume_facts(skill))

    assert SECRET not in str(refused.value)


@pytest.mark.parametrize(
    ("state", "failure"), [(ResumeState.FAILED, None), (ResumeState.READ, "damaged")]
)
def test_only_a_failed_reading_has_a_reason(state: ResumeState, failure: str | None) -> None:
    with pytest.raises(ValidationError):
        ResumeSummary.model_validate(
            {
                "id": uuid4(),
                "file_name": "cv.pdf",
                "format": "pdf",
                "size_bytes": 1,
                "uploaded_at": datetime.now(UTC),
                "state": state,
                "failure": failure,
            }
        )


def test_a_reading_stored_before_skills_had_doubts_still_loads() -> None:
    stored = resume_facts("Pruning").model_dump(mode="json")
    del stored["skills"][0]["doubts"]

    assert CheckedResume.model_validate(stored).skills[0].doubts == ()


def test_a_reading_stored_before_achievements_were_read_still_loads() -> None:
    stored = resume_facts("Pruning").model_dump(mode="json")
    del stored["achievements"]

    assert CheckedResume.model_validate(stored).achievements == ()
