import re
from collections.abc import Iterator, Sequence
from typing import Final

from applywell.schemas.jobs import WORKPLACES, Workplace
from applywell.services.place_names import fold

_STATING: Final[dict[Workplace, re.Pattern[str]]] = {
    "remote": re.compile(r"\b(?:remote(?:ly)?|work from home|wfh)\b"),
    "hybrid": re.compile(r"\bhybrid\b"),
    "onsite": re.compile(r"\b(?:on[ -]?site|in[ -](?:the[ -])?office|in[ -]person)\b"),
}
_LEAVES_IT_OPEN = re.compile(
    r"\b(?:friendly|optional|possible|flexible|eligible|available|preferred"
    r"|no|not|non|without|except|excluding)\b"
)
_BRACKETED = re.compile(r"[(\[][^()\[\]]*[)\]]")
_BREAK = re.compile(r"[|;/&+\n\u2022\u00b7]|\b(?:or|and)\b")
_TITLE_BREAK = re.compile(r"[()\[\]|,/]|\s[-\u2013\u2014]\s")
_ONLY_THE_WORKPLACE = re.compile(
    r"(?:(?:100%|fully) )?(?:remote|hybrid|on[ -]?site)"
    r"(?: (?:role|position|job|only|us|usa|india))?"
)


def read_workplaces(
    title: str, locations: Sequence[str], stated: Workplace | None
) -> tuple[Workplace, ...]:
    """Where the work is done, or nothing where that is left open for one of the places."""
    texts = tuple(fold(text).casefold() for text in locations)
    if any(_LEAVES_IT_OPEN.search(text) and any(_styles_in(text)) for text in texts):
        return ()
    of_places = [set(_styles_in(piece)) for text in texts for piece in _pieces(text)]
    of_title = {style for part in _title_parts(title) for style in _styles_in(part)}
    known_for_all = stated is not None or bool(of_title) or (of_places and all(of_places))
    if not known_for_all:
        return ()
    found = of_title.union(*of_places, () if stated is None else (stated,))
    return tuple(style for style in WORKPLACES if style in found)


def _styles_in(text: str) -> Iterator[Workplace]:
    return (style for style, stating in _STATING.items() if stating.search(text))


def _pieces(text: str) -> Iterator[str]:
    # "Remote (United States | Canada)" is one place to work from.
    whole_brackets = _BRACKETED.sub(lambda found: _BREAK.sub(" ", found[0]), text)
    return (piece for piece in _BREAK.split(whole_brackets) if piece.strip())


def _title_parts(title: str) -> Iterator[str]:
    # "Remote Sensing Engineer" and "Hybrid Cloud Architect" say what the work is about.
    parts = (part.strip() for part in _TITLE_BREAK.split(fold(title).casefold()))
    return (part for part in parts if _ONLY_THE_WORKPLACE.fullmatch(part))
