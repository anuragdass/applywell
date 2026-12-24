from pydantic import SecretStr

from applywell.services.csrf import CsrfSigner

KEY = SecretStr("a-signing-key-for-these-tests-only")


def test_a_token_is_bound_to_its_subject() -> None:
    signer = CsrfSigner(KEY)

    assert signer.matches("one", signer.token("one"))
    assert not signer.matches("two", signer.token("one"))
    assert not signer.matches("one", "é")


def test_a_token_from_another_key_is_refused() -> None:
    other = CsrfSigner(SecretStr("another-signing-key-for-these-tests"))

    assert not CsrfSigner(KEY).matches("one", other.token("one"))
