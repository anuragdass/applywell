import base64
import hashlib

from applywell.services.session_tokens import TOKEN_BYTES, hash_session_token, new_session_token


def test_a_token_is_random_url_safe_bytes_and_only_its_hash_identifies_it() -> None:
    issued = new_session_token()
    token = issued.token.get_secret_value()

    assert len(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))) == TOKEN_BYTES == 32
    assert issued.token_hash.get_secret_value() == hashlib.sha256(token.encode()).digest()
    assert hash_session_token(issued.token) == issued.token_hash
    assert new_session_token().token.get_secret_value() != token


def test_neither_the_token_nor_its_hash_appears_in_repr() -> None:
    issued = new_session_token()

    assert issued.token.get_secret_value() not in repr(issued)
    assert repr(issued.token_hash.get_secret_value()) not in repr(issued)
