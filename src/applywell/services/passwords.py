import hashlib
import hmac

from pydantic import SecretStr


def password_matches(candidate: str, expected: SecretStr) -> bool:
    return hmac.compare_digest(
        hashlib.sha256(candidate.encode()).digest(),
        hashlib.sha256(expected.get_secret_value().encode()).digest(),
    )
