"""The words of questions and answers that prove nothing by themselves."""

from pydantic import BaseModel, ConfigDict


class AnswerWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    adds_nothing: frozenset[str]
    only_asks: frozenset[str]
    levels: frozenset[str]
    levels_alone: frozenset[str]
