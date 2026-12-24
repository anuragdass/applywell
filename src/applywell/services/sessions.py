import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from itsdangerous import BadData, URLSafeSerializer
from pydantic import SecretStr, ValidationError

from applywell.schemas.sessions import UserSession


class SessionSigner:
    def __init__(self, secret_key: SecretStr, app_password: SecretStr, lifetime: timedelta) -> None:
        key = hmac.digest(
            secret_key.get_secret_value().encode(),
            app_password.get_secret_value().encode(),
            hashlib.sha256,
        )
        self._sessions = URLSafeSerializer(key, salt="session")
        self._csrf = URLSafeSerializer(key, salt="csrf")
        self._lifetime = lifetime
        self._revoked: dict[str, datetime] = {}

    def issue(self) -> tuple[str, UserSession]:
        session = UserSession(
            id=secrets.token_urlsafe(24), expires_at=datetime.now(UTC) + self._lifetime
        )
        return str(self._sessions.dumps(session.model_dump(mode="json"))), session

    def read(self, token: str) -> UserSession | None:
        try:
            session = UserSession.model_validate(self._sessions.loads(token))
        except BadData, ValidationError:
            return None
        if session.expires_at <= datetime.now(UTC) or session.id in self._revoked:
            return None
        return session

    def revoke(self, session: UserSession) -> None:
        now = datetime.now(UTC)
        self._revoked = {key: expiry for key, expiry in self._revoked.items() if expiry > now}
        self._revoked[session.id] = session.expires_at

    def csrf_token(self, subject: str) -> str:
        return str(self._csrf.dumps(subject))

    def csrf_matches(self, subject: str, token: str) -> bool:
        return hmac.compare_digest(self.csrf_token(subject).encode(), token.encode())
