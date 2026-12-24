import hashlib
import secrets

from pydantic import SecretBytes, SecretStr

from applywell.schemas.accounts import SessionToken

TOKEN_BYTES = 32


def hash_session_token(token: SecretStr) -> SecretBytes:
    # A strict encoding error would carry the whole token.
    encoded = token.get_secret_value().encode(errors="surrogatepass")
    return SecretBytes(hashlib.sha256(encoded).digest())


def new_session_token() -> SessionToken:
    token = SecretStr(secrets.token_urlsafe(TOKEN_BYTES))
    return SessionToken(token=token, token_hash=hash_session_token(token))
