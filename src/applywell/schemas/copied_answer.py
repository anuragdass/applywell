"""The fields of an answer in which a model copies from a text of numbered lines."""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, JsonValue


def as_text(value: object) -> str:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def as_line(value: object) -> int:
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value.strip())
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def as_flag(value: object) -> bool:
    return value is True or value == "true"


def as_list(value: object) -> object:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def as_object(value: object) -> object:
    return value if isinstance(value, dict | BaseModel) else {}


def _without_noise(schema: dict[str, JsonValue]) -> None:
    match schema.get("properties"):
        case dict() as properties:
            for field in properties.values():
                if isinstance(field, dict):
                    # Both repeat what the schema says, and every call pays for them.
                    field.pop("default", None)
                    field.pop("title", None)


def at_most[ItemT](limit: int) -> AfterValidator:
    # Checked here and not sent as `maxItems`, which not every provider's strict mode takes.
    def check(items: list[ItemT]) -> list[ItemT]:
        if len(items) > limit:
            raise ValueError(f"has more than {limit} items")
        return items

    return AfterValidator(check)


Text = Annotated[str, BeforeValidator(as_text)]
Flag = Annotated[bool, BeforeValidator(as_flag)]
Line = Annotated[int, BeforeValidator(as_line)]
LineNumbers = Annotated[list[Line], BeforeValidator(as_list), at_most(20)]


class Answer(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, json_schema_extra=_without_noise)
