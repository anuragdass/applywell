"""What a model proposes to prepare a person for an interview."""

from typing import Annotated, Final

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

MOST_QUESTIONS: Final = 12


class DraftedQuestion(Answer):
    """One question that an interviewer is likely to ask."""

    asked_for: Line = Field(description="Number of the requirement that the question tests")
    question: Text = Field(default="", description="The question, as an interviewer would say it")
    facts: LineNumbers = Field(
        default_factory=list,
        description="Numbers of the facts that help to answer it, the best first. Often none",
    )


class InterviewDraft(Answer):
    """The likely questions of one interview."""

    questions: Annotated[
        list[Annotated[DraftedQuestion, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(MOST_QUESTIONS),
    ] = Field(description="The most likely questions first, each about another thing")
