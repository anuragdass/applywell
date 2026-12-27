from pydantic import SecretStr

from applywell.schemas.accounts import PasswordProblem
from applywell.services.password_rules import (
    MIN_NEW_PASSWORD_LENGTH,
    WeakPasswordError,
    check_new_password,
)
from applywell.services.passwords import MAX_PASSWORD_LENGTH

PASSWORD_PROBLEM_MESSAGES = {
    PasswordProblem.TOO_SHORT: f"Use at least {MIN_NEW_PASSWORD_LENGTH} characters.",
    PasswordProblem.TOO_LONG: f"Use no more than {MAX_PASSWORD_LENGTH} characters.",
    PasswordProblem.COMMON: "This password is too easy to guess. Choose a different one.",
    PasswordProblem.MATCHES_EMAIL: "Do not build the password from your email address.",
}


def new_password_errors(email: str, password: SecretStr) -> tuple[str, ...]:
    if not password.get_secret_value():
        return ("Choose a password.",)
    try:
        check_new_password(email, password)
    except WeakPasswordError as error:
        return tuple(PASSWORD_PROBLEM_MESSAGES[problem] for problem in error.problems)
    return ()
