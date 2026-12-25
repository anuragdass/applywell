from dataclasses import dataclass


@dataclass(frozen=True)
class RefusedForm:
    errors: dict[str, tuple[str, ...]]
