from applywell.schemas.stored_resumes import RESUME_FAILURES, ResumeState
from applywell.web.middleware.body_limit import UploadRefusal, UploadRefusedError
from applywell.web.resume_wording import STATE_SENTENCES, failure_sentence, refusal_sentence


def test_every_reason_and_state_has_its_own_sentence() -> None:
    sentences = {failure_sentence(failure) for failure in RESUME_FAILURES}
    assert len(sentences) == len(RESUME_FAILURES)
    assert set(STATE_SENTENCES) == set(ResumeState)
    sentences = {refusal_sentence(UploadRefusedError(refusal)) for refusal in UploadRefusal}
    assert len(sentences) == len(UploadRefusal)
