from typing import Literal

from pydantic import BaseModel, Field


class PageChoice(BaseModel):
    """The better of the two readings of one page."""

    page: int = Field(description="The number of the page, as its tags state it")
    better: Literal["first", "second"] = Field(
        description="The reading in which jobs, courses, lists and labels are whole"
    )


class PageChoices(BaseModel):
    """One choice for every page that was given."""

    pages: list[PageChoice] = Field(description="Every page once")
