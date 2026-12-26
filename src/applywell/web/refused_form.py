from dataclasses import dataclass, field
from typing import Final

# Pydantic names a length limit differently before and after the text is cleaned.
TOO_LONG_TYPES: Final = ("string_too_long", "too_long")


@dataclass(frozen=True)
class RefusedForm:
    errors: dict[str, tuple[str, ...]] = field(repr=False)
