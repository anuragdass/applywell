import re

import pytest
from pydantic import SecretStr

from applywell.services.setup_code import is_setup_code, setup_code

KEY = SecretStr("a-real-secret-key-of-sufficient-length")
OTHER_KEY = SecretStr("another-secret-key-of-sufficient-length")


def test_a_code_belongs_to_one_key_and_gives_nothing_of_it_away() -> None:
    code = setup_code(KEY)

    assert re.fullmatch(r"([A-Z2-7]{4}-){3}[A-Z2-7]{4}", code)
    assert setup_code(KEY) == code
    assert setup_code(OTHER_KEY) != code
    assert is_setup_code(code, KEY)
    assert not is_setup_code(code, OTHER_KEY)


def test_a_code_may_be_typed_loosely() -> None:
    code = setup_code(KEY)

    assert is_setup_code(f"  {code.lower().replace('-', ' ')} ", KEY)


@pytest.mark.parametrize("typed", ["", "-", "ABCD", "é", "\ud800"])
def test_anything_else_is_refused(typed: str) -> None:
    assert not is_setup_code(typed, KEY)
