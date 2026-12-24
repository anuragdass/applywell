from importlib.resources import files

from pydantic import SecretStr

from applywell.schemas.accounts import PasswordProblem
from applywell.services.passwords import PasswordTooLongError, normalised_password

MIN_NEW_PASSWORD_LENGTH = 12
SERVICE_NAME = "applywell"
MIN_NAME_LENGTH = 3
MIN_LETTERLESS_NAME_LENGTH = 8
MAX_REPEATED_UNIT_LENGTH = 4

_COMMON_PASSWORDS = frozenset(
    files(__package__).joinpath("common_passwords.txt").read_text(encoding="utf-8").splitlines()
)


class WeakPasswordError(Exception):
    def __init__(self, problems: tuple[PasswordProblem, ...]) -> None:
        super().__init__(f"the password breaks these rules: {', '.join(problems)}")
        self.problems = problems


def _letters_and_digits(text: str) -> str:
    return "".join(character for character in text.casefold() if character.isalnum())


def _adds_nothing_to(password: str, name: str) -> bool:
    bare_password, bare_name = _letters_and_digits(password), _letters_and_digits(name)
    has_letters = any(map(str.isalpha, bare_name))
    shortest_matched = MIN_NAME_LENGTH if has_letters else MIN_LETTERLESS_NAME_LENGTH
    if len(bare_name) < shortest_matched or bare_name not in bare_password:
        return False
    return not any(map(str.isalpha, bare_password.replace(bare_name, "")))


def _repeats_a_short_unit(password: str) -> bool:
    return any(
        (password[:length] * len(password))[: len(password)] == password
        for length in range(1, MAX_REPEATED_UNIT_LENGTH + 1)
    )


def _is_common(password: str) -> bool:
    return (
        password in _COMMON_PASSWORDS
        or _repeats_a_short_unit(password)
        or _adds_nothing_to(password, SERVICE_NAME)
    )


def _password_problems(email: str, password: SecretStr) -> tuple[PasswordProblem, ...]:
    try:
        text = normalised_password(password)
    except PasswordTooLongError:
        return (PasswordProblem.TOO_LONG,)
    folded = text.casefold()
    local_part = email.rpartition("@")[0]
    names = (email, local_part, local_part.partition("+")[0])
    broken = {
        PasswordProblem.TOO_SHORT: len(text) < MIN_NEW_PASSWORD_LENGTH,
        PasswordProblem.COMMON: _is_common(folded),
        PasswordProblem.MATCHES_EMAIL: any(_adds_nothing_to(folded, name) for name in names),
    }
    return tuple(problem for problem, is_broken in broken.items() if is_broken)


def check_new_password(email: str, password: SecretStr) -> None:
    if problems := _password_problems(email, password):
        raise WeakPasswordError(problems)
