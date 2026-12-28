"""The words that write, limit and surround a number."""

import tomllib
from functools import cache
from importlib.resources import files

from applywell.schemas.number_words import NumberWords


@cache
def number_words() -> NumberWords:
    listed = files(__package__).joinpath("number_words.toml")
    return NumberWords.model_validate(tomllib.loads(listed.read_text(encoding="utf-8")))
