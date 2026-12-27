"""Which number of years grammar ties to what; no number is ever moved to another name."""

import re
from functools import lru_cache

from applywell.services.experience_figures import MENTION, NUMBER, Figure, figure_beside
from applywell.services.experience_text import Sentence
from applywell.services.posting_requirements.wording import folded, speaks_of_the_applicant

_NUMBER = rf"{NUMBER}\+?"
_LENGTH = rf"{_NUMBER}(?:\s*(?:-|to)\s*{_NUMBER})?\s*(?:years?|yrs?\.?|months?)'?"
_IN_ALL = (
    r"(?:(?:total|overall|work|relevant|professional|industry|related|prior|proven|full-time|"
    r"practical)\s+)*(?:experience|exp\b)"
)

# "5 years of relevant experience in Java": nothing between them starts another thought.
_LINKS = re.compile(r"(?:['\s+.]|\b(?:or more|plus)\b)*((?:[\w/'-]+\s+){0,8})")
_ANOTHER_THOUGHT = frozenset(
    {"and", "or", "with", "including", "plus", "that", "who", "which", "where", "while", "but"}
    | {"for", "at", "on", "by", "using", "to", "from", "age", "ago", "old"}
)
_OPENS_THE_LINK = frozenset({"of", "in", "with", "as", "on", "using"})
_MOST_WORDS, _MOST_WORDS_OF_EXPERIENCE = 4, 7
# "Java (3 years)", "Java: 3 years", "supervised a desk for at least one year".
_REACHES = re.compile(
    r"\s*[(:,-]?\s*(?:(?:experience|of|for)\b\s*)*(?:(?:at least|minimum(?: of)?|min\.?)\s+)?"
)
_ENDS = re.compile(
    r"'?\s*(?:\+|or more)?\s*(?:(?:of )?experience)?\s*(?:required|needed|minimum)?"
    r"\s*(?:[).;,]|$)"
)

_NAMES_NO_SUBJECT = re.compile(
    rf"(?:{_IN_ALL}\s*[:-]?\s*)?{_LENGTH}(?:\s+(?:of\s+)?{_IN_ALL})?|{_IN_ALL}"
)


# "12 months of experience in the last three years" asks for 12 months; an age is no experience.
_A_WINDOW = re.compile(r"\b(?:in|within|over|during) the (?:last|past) $")
_AN_AGE = re.compile(r"'?\s*(?:old|of age)\b")
_THE_FIRM = re.compile(r"\b(?:we|we've|our|us)\b")
# "A visa valid for 3 years" and "commit to 2 years" speak of no experience.
_A_TERM = re.compile(r"\b(?:valid\w*|visa|commit\w*|contract|bond)\b")


@lru_cache(maxsize=256)
def figures(low: str) -> tuple[Figure, ...]:
    whole = Sentence(0, len(low))
    return tuple(
        figure
        for mention in MENTION.finditer(low)
        if mention["unit"] and (figure := figure_beside(low, mention, whole))
    )


def _is_linked(between: str) -> bool:
    found = _LINKS.fullmatch(between)
    if found is None:
        return False
    words = found[1].split()
    if words and words[0] in _OPENS_THE_LINK:
        words = words[1:]
    # "experience with X" links X as "of X" does.
    words = [
        word
        for before, word in zip(["", *words], words, strict=False)
        if not (before == "experience" and word in _OPENS_THE_LINK)
    ]
    most = _MOST_WORDS_OF_EXPERIENCE if "experience" in words else _MOST_WORDS
    return len(words) <= most and _ANOTHER_THOUGHT.isdisjoint(words)


def is_tied(sentence: str, start: int, end: int, years: float) -> bool:
    """Whether these are the fewest years that the sentence asks of what stands at these places."""
    low = folded(sentence)
    for figure in figures(low):
        if figure.minimum != years:
            continue
        if figure.end <= start and _is_linked(low[figure.end : start]):
            return True
        if (
            figure.start >= end
            and _REACHES.fullmatch(low, end, figure.start)
            and _ENDS.match(low, figure.end)
        ):
            return True
    return False


def applicants_length(sentence: str, claimed: float, *, listed: bool) -> tuple[int, int] | None:
    """Where the sentence asks this many years of experience of the applicant."""
    low = folded(sentence)
    of_experience = re.search(_IN_ALL, low) is not None
    if not speaks_of_the_applicant(low) and (
        _THE_FIRM.search(low) or not (listed or of_experience)
    ):
        return None
    if not of_experience and _A_TERM.search(low):
        return None
    return next(
        (
            (figure.start, figure.end)
            for figure in figures(low)
            if figure.minimum == claimed
            and not _A_WINDOW.search(low, 0, figure.start)
            and not _AN_AGE.match(low, figure.end)
        ),
        None,
    )


def length_in(name: str) -> float | None:
    """The fewest years of a length that stands where a name should."""
    return next((figure.minimum for figure in figures(folded(name))), None)


def names_no_subject(name: str) -> bool:
    """ "2 to 4 years" and "experience" name no subject."""
    return _NAMES_NO_SUBJECT.fullmatch(folded(name)) is not None
