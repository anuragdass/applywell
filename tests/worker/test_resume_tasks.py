import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from applywell.clients.chat_model import CutOffAnswerError, EmptyAnswerError
from applywell.schemas.stored_resumes import ResumeClaim
from applywell.worker import resume_tasks


def test_a_breakage_is_logged_although_it_cannot_be_recorded(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    claim = ResumeClaim(
        resume_id=uuid4(), account_id=uuid4(), leased_until=datetime.now(UTC), attempt=1
    )

    def breaks(work: object) -> None:
        raise KeyError("Asha Testperson")

    def unreachable(work: object) -> None:
        raise OperationalError("UPDATE resumes", None, ConnectionError())

    monkeypatch.setattr(resume_tasks, "run_slow_in_worker", breaks)
    monkeypatch.setattr(resume_tasks, "run_in_worker", unreachable)

    with caplog.at_level(logging.ERROR), pytest.raises(OperationalError):
        resume_tasks._read_claimed(claim)

    assert f"Resume {claim.resume_id} not read, something broke" in caplog.text
    assert "ResumeReadingBrokeError: KeyError" in caplog.text


@pytest.mark.parametrize(
    ("error", "problem"),
    [
        (CutOffAnswerError, "CutOffAnswerError, see LLM_MAX_OUTPUT_TOKENS"),
        (EmptyAnswerError, "EmptyAnswerError, perhaps out of room: see LLM_MAX_OUTPUT_TOKENS"),
    ],
)
def test_the_log_of_an_answer_without_room_names_the_setting_that_gives_it(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: type[Exception],
    problem: str,
) -> None:
    claim = ResumeClaim(
        resume_id=uuid4(), account_id=uuid4(), leased_until=datetime.now(UTC), attempt=1
    )

    def refused(work: object) -> None:
        raise error("Asha Testperson")

    monkeypatch.setattr(resume_tasks, "run_slow_in_worker", refused)

    resume_tasks._read_claimed(claim)

    assert f"Resume {claim.resume_id} not read ({problem})" in caplog.text
    assert "Asha" not in caplog.text
