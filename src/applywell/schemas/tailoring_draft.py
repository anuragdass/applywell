"""What a model proposes to fit a resume to a job, and what it says of it on a second look."""

from typing import Annotated, Final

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

MOST_REWORDINGS: Final = 8


class DraftedRewording(Answer):
    """One point of the resume in other words."""

    point: Line = Field(description="Number of the point")
    text: Text = Field(default="", description="The same statement, worded for this job")


class TailoringDraft(Answer):
    """How to show one person's work to one employer."""

    points_first: LineNumbers = Field(
        default_factory=list,
        description="Numbers of the points that matter most for this job, the best first",
    )
    skills_first: LineNumbers = Field(
        default_factory=list,
        description="Numbers of the skills that this job asks for, the most important first",
    )
    rewordings: Annotated[
        list[Annotated[DraftedRewording, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(MOST_REWORDINGS),
    ] = Field(
        default_factory=list,
        description="Only points that become clearer for this job in other words. Often none",
    )


class RewordingVerdict(Answer):
    """Whether one rewording still says the same."""

    point: Line = Field(description="Number of the pair")
    same: Flag = Field(
        default=False, description="True only if the new text claims nothing beyond the original"
    )


class RewordingReview(Answer):
    """The verdicts on the rewordings of one resume."""

    verdicts: Annotated[
        list[Annotated[RewordingVerdict, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(MOST_REWORDINGS),
    ] = Field(description="One for each pair, in their order")
