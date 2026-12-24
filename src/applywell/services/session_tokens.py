import hashlib
import secrets

from pydantic import SecretBytes, SecretStr

from applywell.schemas.accounts import SessionToken

TOKEN_BYTES = 32


def hash_session_token(token: SecretStr) -> SecretBytes:
    return SecretBytes(hashlib.sha256(token.get_secret_value().encode()).digest())


def new_session_token() -> SessionToken:
    token = SecretStr(secrets.token_urlsafe(TOKEN_BYTES))
    return SessionToken(token=token, token_hash=hash_session_token(token))
