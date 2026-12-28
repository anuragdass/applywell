"""What a model writes into an email to a recruiter, and what it says of it on a second look."""

from typing import Annotated

from pydantic import BeforeValidator, Field

from applywell.schemas.copied_answer import (
    Answer,
    Flag,
    Line,
    LineNumbers,
    Text,
    as_list,
    as_object,
    at_most,
)


class DraftedSentence(Answer):
    """One sentence of the email about the person."""

    facts: LineNumbers = Field(
        default_factory=list, description="Numbers of the facts that the sentence tells"
    )
    text: Text = Field(default="", description="The sentence, in the first person")


class LetterDraft(Answer):
    """The part of the email that tells what the person has done."""

    sentences: Annotated[
        list[Annotated[DraftedSentence, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(8),
    ] = Field(description="2 or 3 sentences that read well one after another")


class SentenceVerdict(Answer):
    """Whether one sentence is true."""

    sentence: Line = Field(description="Number of the sentence")
    proven: Flag = Field(
        default=False, description="True only if the facts below it prove all that it claims"
    )


class LetterReview(Answer):
    """The verdicts on the sentences of one email."""

    verdicts: Annotated[
        list[Annotated[SentenceVerdict, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(8),
    ] = Field(description="One for each sentence, in their order")
