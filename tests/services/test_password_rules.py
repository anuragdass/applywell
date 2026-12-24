import unicodedata

import pytest
from pydantic import SecretStr

from applywell.schemas.accounts import PasswordProblem
from applywell.services.password_rules import (
    MIN_NEW_PASSWORD_LENGTH,
    WeakPasswordError,
    check_new_password,
)
from applywell.services.passwords import MAX_PASSWORD_LENGTH

EMAIL = "jane.doe+jobs@example.com"
TOO_SHORT = PasswordProblem.TOO_SHORT
TOO_LONG = PasswordProblem.TOO_LONG
COMMON = PasswordProblem.COMMON
MATCHES_EMAIL = PasswordProblem.MATCHES_EMAIL


def problems(password: str, email: str = EMAIL) -> set[PasswordProblem]:
    try:
        check_new_password(email, SecretStr(password))
    except WeakPasswordError as error:
        return set(error.problems)
    return set()


@pytest.mark.parametrize(
    "password",
    [
        "tangerine vow at dusk",
        "quiet harbour lantern",
        "only lower case words here",
        "7391 0458 2264 5180",
        "jane.doe loves the sea",
        "\u00e9" * 3 + "tude au bord de mer",
        "x" * 5 + "-marmalade-" + "y" * 5,
        "correct horse ".ljust(MAX_PASSWORD_LENGTH, "z"),
        "plumsplumsplums",
    ],
)
def test_a_reasonable_password_is_accepted_without_composition_rules(password: str) -> None:
    assert problems(password) == set()


def test_the_minimum_length_counts_composed_characters() -> None:
    words = "\u00e9l\u00e8ves br\u00fbl\u00e9s derri\u00e8re la vieille grange"
    enough = words[:MIN_NEW_PASSWORD_LENGTH]
    short = enough[:-1]

    assert problems(unicodedata.normalize("NFD", enough)) == set()
    assert problems(unicodedata.normalize("NFD", short)) == {TOO_SHORT}


@pytest.mark.parametrize("password", ["", "tangerine v"])
def test_a_short_password_is_refused(password: str) -> None:
    assert TOO_SHORT in problems(password)


@pytest.mark.parametrize("length", [MAX_PASSWORD_LENGTH + 1, 100_000])
def test_an_over_long_password_is_refused(length: int) -> None:
    assert problems("tangerine vow " * (length // 14) + "q" * (length % 14)) == {TOO_LONG}


@pytest.mark.parametrize(
    "password",
    [
        "123456789987654321",
        "qwertyuiopasdfgh",
        "QWERTYUIOPASDFGH",
        "PasswordPassword",
        "aaaaaaaaaaaaaaaa",
        "abcabcabcabcabca",
        "abcdabcdabcdabcd",
        "applywell-2026-!!",
        "applywell1234567890",
        "ApplyWell-ApplyWell",
    ],
)
def test_a_common_or_expected_password_is_refused(password: str) -> None:
    assert problems(password) == {COMMON}


@pytest.mark.parametrize(
    "password",
    [
        "jane.doe+jobs@example.com",
        "JANE.DOE+JOBS@EXAMPLE.COM",
        "jane.doe+jobs@example.com1!",
        "jane.doe2026!!!!!",
        "JaneDoe!!!!123456",
        "1234-jane_doe-99!",
        "janedoejanedoejanedoe",
        "jane.doe+jobs-2026",
    ],
)
def test_the_email_address_with_trivial_additions_is_refused(password: str) -> None:
    assert MATCHES_EMAIL in problems(password)


@pytest.mark.parametrize(
    ("password", "email"),
    [
        ("a1a2a3a4a5a6a7a8", "a@example.com"),
        ("7391 0123 2264 5180", "123@example.com"),
        ("1234567 !! 4455 66", "1234567@example.com"),
        ("theory of nothing", "the@example.com"),
    ],
    ids=["one letter name", "short number", "number below the limit", "name inside other words"],
)
def test_a_name_that_does_not_give_the_password_away_is_not_matched(
    password: str, email: str
) -> None:
    assert problems(password, email) == set()


@pytest.mark.parametrize(
    ("password", "email"),
    [
        ("john12345678", "john@example.com"),
        ("maria19870514", "maria@example.com"),
        ("sam & 73!92#4481 & 05", "sam@example.com"),
        ("kestrel 4829 1773", "kestrel@example.com"),
        ("12345678 !! 4455", "12345678@example.com"),
    ],
    ids=["counting row", "birth date", "short name", "long additions", "number at the limit"],
)
def test_a_name_with_any_number_of_digits_and_symbols_is_matched(password: str, email: str) -> None:
    assert MATCHES_EMAIL in problems(password, email)


def test_a_two_letter_name_is_too_short_to_give_a_password_away() -> None:
    assert problems("jo 4829 1773 0458", "jo@example.com") == set()


def test_every_broken_rule_is_reported() -> None:
    assert problems("aaaaaaa", "aaaaaaa@example.com") == {TOO_SHORT, COMMON, MATCHES_EMAIL}


def test_a_refusal_does_not_carry_the_password() -> None:
    with pytest.raises(WeakPasswordError) as error:
        check_new_password(EMAIL, SecretStr("qwertyuiopasdfgh"))

    assert "qwertyuiopasdfgh" not in f"{error.value} {error.value!r}"
