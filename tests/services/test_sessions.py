from datetime import timedelta

from pydantic import SecretStr

from job_agent.services.passwords import password_matches
from job_agent.services.sessions import SessionSigner

KEY = SecretStr("a-signing-key-for-these-tests-only")
PASSWORD = SecretStr("the-password")


def make_signer(password: SecretStr = PASSWORD, seconds: int = 60) -> SessionSigner:
    return SessionSigner(KEY, password, timedelta(seconds=seconds))


def test_issued_session_can_be_read() -> None:
    signer = make_signer()
    token, session = signer.issue()

    assert signer.read(token) == session


def test_tampered_token_is_rejected() -> None:
    signer = make_signer()
    token, _ = signer.issue()

    assert signer.read(token[:-2] + ("aa" if token[-2:] != "aa" else "bb")) is None
    assert signer.read("nonsense") is None


def test_expired_session_is_rejected() -> None:
    signer = make_signer(seconds=0)
    token, _ = signer.issue()

    assert signer.read(token) is None


def test_changing_the_password_signs_everyone_out() -> None:
    token, _ = make_signer().issue()

    assert make_signer(SecretStr("another-password")).read(token) is None


def test_revoked_session_is_rejected() -> None:
    signer = make_signer()
    token, session = signer.issue()

    signer.revoke(session)

    assert signer.read(token) is None


def test_csrf_token_is_bound_to_its_subject() -> None:
    signer = make_signer()

    assert signer.csrf_matches("one", signer.csrf_token("one"))
    assert not signer.csrf_matches("two", signer.csrf_token("one"))
    assert not signer.csrf_matches("one", "é")


def test_password_comparison() -> None:
    assert password_matches("the-password", PASSWORD)
    assert not password_matches("the-passwor", PASSWORD)
    assert not password_matches("pässword", PASSWORD)
