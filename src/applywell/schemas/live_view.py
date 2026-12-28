"""What passes between a page in the browser and the person who looks at it and acts on it."""

from typing import Annotated, Final, Literal

from pydantic import Field, StringConstraints

from applywell.schemas.application_forms import FormModel

LONGEST_PICTURE: Final = 4_000_000
LONGEST_TYPING: Final = 1000
MOST_MOVES: Final = 50

type Share = Annotated[float, Field(ge=0, le=1)]
"""Of the width or the height of the page as it is shown."""
type Extent = Annotated[int, Field(ge=1, le=10_000)]
type Distance = Annotated[float, Field(ge=-10_000, le=10_000)]
# A line break would press Enter, and Enter can send the form.
type TypedText = Annotated[
    str, StringConstraints(min_length=1, max_length=LONGEST_TYPING, pattern=r"^[^\p{Cc}]+$")
]
type PageKey = Literal[
    "Enter",
    "Tab",
    "Shift+Tab",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
]


class PageFrame(FormModel):
    kind: Literal["frame"] = "frame"
    width: Extent
    height: Extent
    picture: str = Field(repr=False, max_length=LONGEST_PICTURE)
    """A JPEG in base64."""


class NothingNew(FormModel):
    """Its delivery tells how many people are looking."""

    kind: Literal["nothing_new"] = "nothing_new"


type ViewMessage = Annotated[PageFrame | NothingNew, Field(discriminator="kind")]


class Look(FormModel):
    """Somebody has begun to look, on a screen that has this much room."""

    kind: Literal["look"] = "look"
    width: Extent
    height: Extent


class PointerMove(FormModel):
    kind: Literal["pointer"] = "pointer"
    action: Literal["move", "down", "up"]
    x: Share
    y: Share


class WheelTurn(FormModel):
    kind: Literal["wheel"] = "wheel"
    x: Share
    y: Share
    across: Distance
    down: Distance


class KeyPress(FormModel):
    kind: Literal["key"] = "key"
    key: PageKey


class Typing(FormModel):
    kind: Literal["typing"] = "typing"
    text: TypedText = Field(repr=False)


type HandMove = Annotated[
    Look | PointerMove | WheelTurn | KeyPress | Typing, Field(discriminator="kind")
]


class HandMoves(FormModel):
    """In the order in which the person made them."""

    moves: tuple[HandMove, ...] = Field(min_length=1, max_length=MOST_MOVES)
