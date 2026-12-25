from dataclasses import dataclass, field


@dataclass(frozen=True)
class RefusedForm:
    errors: dict[str, tuple[str, ...]] = field(repr=False)
