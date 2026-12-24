import hmac

from itsdangerous import URLSafeSerializer
from pydantic import SecretStr


class CsrfSigner:
    def __init__(self, secret_key: SecretStr) -> None:
        self._serializer = URLSafeSerializer(secret_key.get_secret_value(), salt="csrf")

    def token(self, subject: str) -> str:
        return str(self._serializer.dumps(subject))

    def matches(self, subject: str, token: str) -> bool:
        return hmac.compare_digest(self.token(subject).encode(), token.encode())
