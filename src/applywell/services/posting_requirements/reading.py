import re
import secrets

from applywell.chains.posting_requirements import posting_requirements_chain
from applywell.config import Settings
from applywell.schemas.requirements import PostingRequirements
from applywell.services.posting_requirements.checking import Posting, RequirementCheck
from applywell.services.posting_requirements.errors import (
    PostingTooLongError,
    TooLittleReadError,
    UnsupportedLanguageError,
)
from applywell.services.posting_requirements.sections import lines_worth_reading, sections_of
from applywell.services.posting_requirements.wording import sentences_of
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders
from applywell.services.quoting.numbering import numbered

_WORD = re.compile(r"[^\W\d_]+")
# Words that English uses constantly and that French, German, Spanish and the like do not have.
_ENGLISH_WORDS = frozenset(
    {"the", "and", "of", "to", "with", "for", "you", "your", "our", "are", "is", "be", "will"}
    | {"we", "or", "this", "that", "have", "experience", "skills", "years", "work", "from"}
    | {"their", "they"}
)
# Fewer words than this say too little about the language.
_FEWEST_WORDS_TO_JUDGE = 40
_SMALLEST_ENGLISH_SHARE = 0.08
# A posting this many times longer than what can be sent is not even searched.
_MOST_TIMES_WHAT_IS_SENT = 8


def _is_english(text: str) -> bool:
    words = _WORD.findall(text.lower())
    if len(words) < _FEWEST_WORDS_TO_JUDGE:
        return True
    return sum(word in _ENGLISH_WORDS for word in words) / len(words) >= _SMALLEST_ENGLISH_SHARE


def posting_text(title: str, description: str) -> str:
    """Line 1 is the title, so that every name can be pointed at by a line number."""
    return "\n".join((" ".join(title.split()), "", *description.splitlines()))


def _without_orders(text: str) -> str:
    """Every line keeps its number; an order to a model and what follows it on its line go."""
    lines = text.split("\n")
    for start, end in find_orders(text, POSTING_ORDERS):
        for number in range(text.count("\n", 0, start), text.count("\n", 0, end) + 1):
            line = lines[number]
            # A line with no order of its own only continues one, and goes whole.
            cut = next(
                (a for a, b in sentences_of(line) if find_orders(line[a:b], POSTING_ORDERS)), 0
            )
            lines[number] = line[:cut].rstrip()
    return "\n".join(lines)


def _chosen(written: str, max_bytes: int) -> tuple[Posting, str]:
    """All that may ask something of the applicant, or else only the headed lists of the job."""
    text = _without_orders(written)
    lines = text.split("\n")
    sections = [None, *sections_of(lines[1:])]
    shown = numbered(text).split("\n")
    size = 0
    for headed_only in (False, True):
        sent = lines_worth_reading(lines, sections, headed_only=headed_only)
        if headed_only and not any(sections[number - 1] in ("must", "nice") for number in sent):
            break
        chosen = "\n".join(shown[number - 1] for number in sent)
        size = len(chosen.encode())
        if size <= max_bytes:
            posting = Posting(
                text,
                sections,
                frozenset(sent),
                partly_read=headed_only,
                instructions_found=text != written,
            )
            return posting, chosen
    raise PostingTooLongError(size, max_bytes)


async def extract_posting_requirements(
    title: str, description: str, settings: Settings
) -> PostingRequirements:
    max_bytes = settings.posting_requirements_max_bytes
    if (size := len(description.encode())) > max_bytes * _MOST_TIMES_WHAT_IS_SENT:
        raise PostingTooLongError(size, max_bytes)
    text = posting_text(title, description)
    if not _is_english(text):
        raise UnsupportedLanguageError
    posting, chosen = _chosen(text, max_bytes)
    chain = posting_requirements_chain(settings)
    answer = await chain.ainvoke({"posting": chosen, "nonce": secrets.token_hex(8)})
    check = RequirementCheck(posting)
    result = check.check(answer)
    if check.has_read_too_little(result):
        raise TooLittleReadError(result.dropped, result.instructions_found)
    return result
