from typing import Final

from pydantic import BaseModel, Field

UNREADABLE_WORD: Final = "[?]"


class PageCopy(BaseModel):
    """The text of one page of a resume, copied line by line from its picture."""

    lines: list[str] = Field(
        description="Every line of the page in reading order, copied exactly as it is printed. "
        f"{UNREADABLE_WORD} stands in place of each word that cannot be read. "
        "Empty for a page without text"
    )
