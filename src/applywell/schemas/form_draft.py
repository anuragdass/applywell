"""What a model writes into a form, and what it says of it on a second look."""

from typing import Annotated

from pydantic import BeforeValidator, Field

from applywell.schemas.copied_answer import (
    Answer,
    Line,
    LineNumbers,
    Text,
    as_list,
    as_object,
    at_most,
)


def _as_flag(value: object) -> bool:
    return value is True or value == "true"


type Flag = Annotated[bool, BeforeValidator(_as_flag)]


class DraftedAnswer(Answer):
    """The answer to one question."""

    question: Line = Field(description="Number of the question")
    facts: LineNumbers = Field(
        default_factory=list, description="Numbers of the facts that prove the answer"
    )
    known: Flag = Field(default=False, description="True only if those facts settle the question")
    choices: LineNumbers = Field(
        default_factory=list, description="Numbers of the choices taken. Empty if none are listed"
    )
    text: Text = Field(
        default="", description="The answer in words. Empty if the question lists choices"
    )


class FormDraft(Answer):
    """The answers to the questions of one application form."""

    answers: Annotated[
        list[Annotated[DraftedAnswer, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(60),
    ] = Field(description="One for each question, in their order")


class AnswerVerdict(Answer):
    """Whether one answer is proven."""

    question: Line = Field(description="Number of the question")
    proven: Flag = Field(
        default=False, description="True only if the facts below it prove all that it claims"
    )


class FormReview(Answer):
    """The verdicts on the answers of one application form."""

    verdicts: Annotated[
        list[Annotated[AnswerVerdict, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(60),
    ] = Field(description="One for each answer, in their order")
