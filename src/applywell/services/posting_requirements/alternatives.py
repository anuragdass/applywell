"""Which names replace each other. The model says so; the posting's words may only loosen it."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from applywell.schemas.requirements import Strength
from applywell.services.experience_figures import NUMBER
from applywell.services.experience_text import BULLET
from applywell.services.posting_requirements.wording import folded

type Link = Literal["or", "and", "comma"] | None

_ARTICLE = r"(?:(?:a|an|the|in|with) )?"
# "A degree, or five years in a finance team": the length stands between the two choices.
_LENGTH_IN = (
    rf"(?:(?:at least|(?:a )?minimum(?: of)?) )?"
    rf"(?:{NUMBER}\+?(?: ?(?:-|to) ?{NUMBER})? (?:years?|yrs?|months?)'? )?"
    r"(?:(?:of )?(?:equivalent |relevant |practical )?experience )?(?:(?:in|with|of|as|on) )?"
)
_OR = re.compile(rf" ?,? ?(?:or|and/or|/) ?{_LENGTH_IN}{_ARTICLE}")
_AND = re.compile(rf" ?,? ?(?:and|&|as well as|plus) ?{_ARTICLE}")
_COMMA = re.compile(r" ?, ?")
_BARE_CHOICE = re.compile(r" ?,? ?(?:or|and/or|/)? ?")

_EXAMPLES = r"such as|e\.g\.,?|for example,?|for instance,?|(?<!would )(?<!'d )like"
_EXAMPLES_BEFORE = re.compile(rf"\b(?:{_EXAMPLES}) ?[:(]? ?{_ARTICLE}$")
_ONE_OF_BEFORE = re.compile(
    r"\b(?:either|choose between|(?:one|any)(?: or (?:more|both))? of)\b[^.;]{0,60}\.?$"
)
_ANOTHER_BEFORE = re.compile(rf"(?:\bor|/) ?{_LENGTH_IN}{_ARTICLE}$")
# "BLS and ACLS certification": what may lead into the first item of a list.
_LEAD_INS = frozenset(
    {"a", "an", "the", "in", "with", "for", "of", "on", "either", "both", "hold", "have"}
    | {"valid", "current"}
)

# A list is followed this far, and no item of one is longer than this.
_REACH = 400
_ITEM_WORDS = 4
# "You must drive, no licence or degree needed": no list goes on past one of these.
_TURNS_AWAY = frozenset({"no", "not", "but"})
_PREPOSITIONS = frozenset({"in", "with", "for", "of", "on", "at", "to", "using"})
_SENTENCE_STOP = re.compile(r"[.;:!?](?=\s|$)|\n")
_CONNECTIVES: dict[str, Literal["or", "and"]] = {
    "or": "or",
    "and/or": "or",
    "and": "and",
    "&": "and",
}
_ADMITS_MORE = re.compile(
    r"\b(?:etc|whichever|similar|amongs?t? others|the like|comparable|"
    r"also (?:accepted|welcome|fine|considered)|is fine too)\b"
)
# "Java, Go or Kotlin" with Go left out of the answer.
_AN_ITEM_BETWEEN = re.compile(r" ?, ?[\w+#./'-]+(?: [\w+#./'-]+){0,3} ?(?:,|\bor\b)")
_LIST_SEPARATOR = re.compile(r",|/|\b(?:or|and/or|and)\b")


@dataclass(frozen=True)
class Name:
    """A proven name: where the posting writes it, and what the answer's item claims of it."""

    start: int
    end: int
    item: int
    strength: Strength
    years: float | None


def _between(text: str, start: int, end: int) -> str:
    piece = text[start:end]
    return "\n" if "\n" in piece else re.sub(r"\s+", " ", folded(piece))


def _link(gap: str) -> Link:
    if _OR.fullmatch(gap):
        return "or"
    if _AND.fullmatch(gap):
        return "and"
    return "comma" if _COMMA.fullmatch(gap) else None


def _rest_of_sentence(text: str, position: int) -> str:
    rest = folded(text[position : position + _REACH])
    stop = _SENTENCE_STOP.search(rest)
    return rest[: stop.start()] if stop else rest


def _closing(text: str, position: int) -> Literal["or", "and", "both"] | None:
    """What closes the list that goes on from here, if one does. "Both" is an "or" that adds
    nothing to what is listed."""
    rest = _rest_of_sentence(text, position)
    if rest.lstrip().startswith("/"):
        return "or"
    found: Literal["and"] | None = None
    for number, segment in enumerate(rest.split(",")):
        words = segment.replace("(", " ").replace(")", " ").split()
        # "Pattern cutting in Gerber" goes on to say something of the name, and lists nothing.
        if words and (words[0] in _TURNS_AWAY or (number == 0 and words[0] in _PREPOSITIONS)):
            break
        short = len(words) <= _ITEM_WORDS
        # "and the like" is no "and".
        if short and _ADMITS_MORE.search(segment):
            return "or"
        opening = words[: _ITEM_WORDS + 1]
        place = next((at for at, word in enumerate(opening) if word in _CONNECTIVES), None)
        if place is None:
            if not short:
                break
        # "Information and Computer Technology, Networking or similar" is closed by the "or".
        elif _CONNECTIVES[opening[place]] == "and":
            found = "and"
        elif found is None or place == 0:
            return "both" if words[place + 1 : place + 2] == ["both"] else "or"
    return found


def _before(text: str, position: int) -> str:
    start = text.rfind("\n", 0, position) + 1
    return folded(text[max(start, position - _REACH) : position])


def _leads_a_choice(text: str, position: int) -> bool:
    before = _before(text, position)
    return bool(_EXAMPLES_BEFORE.search(before) or _ONE_OF_BEFORE.search(before))


def _resolved(text: str, names: Sequence[Name]) -> list[Link]:
    """A comma means what closes its list: "A, B or C" is a choice, "A, B and C" is not."""
    links = [_link(_between(text, a.end, b.start)) for a, b in pairwise(names)]
    closing: Link = None
    for index in reversed(range(len(links))):
        if links[index] == "comma":
            if closing is None and (found := _closing(text, names[index + 1].end)):
                closing = "or" if found == "both" else found
            links[index] = closing or "comma"
        else:
            closing = links[index]
    run_start = 0
    for index, link in enumerate(links):
        if link is None:
            run_start = index + 1
        elif _leads_a_choice(text, names[run_start].start):
            links[index] = "or"
    return links


def _stand_apart(text: str, first: Name, second: Name) -> bool:
    """Whether they are separate items of a list, with nothing to say that one of them will do."""
    between = text[first.end : second.start]
    if "\n" not in between:
        return False
    if re.sub(r"[\W_]+", " ", folded(between)).strip() in ("or", "and or"):
        return False
    start = text.rfind("\n", 0, first.start)
    while start > 0:
        above = text.rfind("\n", 0, start)
        line = text[above + 1 : start].rstrip()
        # The heading of the list: a line that is no item of it, or that ends in a colon.
        if line and (line.endswith(":") or not BULLET.match(line)):
            return not _ONE_OF_BEFORE.search(folded(line))
        start = above
    return True


def grouped(text: str, names: Sequence[Name]) -> list[list[Name]]:
    """`names` in the order of the text, none overlapping another.

    The names of one item stay together unless the posting joins them with "and" or lists them
    apart. Names of different items come together where the posting writes "or" between them.
    """
    links = _resolved(text, names)
    groups = {name: [name] for name in names}

    def join(first: Name, second: Name) -> None:
        kept, moved = groups[first], groups[second]
        if kept is moved:
            return
        kept.extend(moved)
        for name in moved:
            groups[name] = kept

    for (first, second), link in zip(pairwise(names), links, strict=True):
        if link == "or":
            join(first, second)
    # A list in brackets that the answer split into items: only names claimed alike go together.
    start = 0
    for end, link in enumerate([*links, None], 1):
        if link != "comma" or names[end - 1].strength != names[end].strength:
            if _is_bracketed_examples(text, names[start:end]):
                for name in names[start + 1 : end]:
                    join(names[start], name)
            start = end
    positions = {name: index for index, name in enumerate(names)}
    items: dict[int, list[Name]] = {}
    for name in names:
        items.setdefault(name.item, []).append(name)
    for members in items.values():
        for first, second in pairwise(members):
            next_to = positions[second] == positions[first] + 1
            required_both = next_to and links[positions[first]] == "and"
            if not (required_both or _stand_apart(text, first, second)):
                join(first, second)
    unique = {id(group): sorted(group, key=lambda name: name.start) for group in groups.values()}
    return sorted(unique.values(), key=lambda group: group[0].start)


def are_bare_choices(text: str, names: Sequence[Name]) -> bool:
    """Whether nothing but "or" and commas stands between them."""
    return all(
        _BARE_CHOICE.fullmatch(_between(text, first.end, second.start))
        for first, second in pairwise(names)
    )


def _is_one_of_more(text: str, group: Sequence[Name]) -> bool:
    """Whether "one of" stands before a list that holds more than these."""
    found = _ONE_OF_BEFORE.search(_before(text, group[0].start))
    if not found:
        return False
    return "," in found[0] or _rest_of_sentence(text, group[-1].end).lstrip().startswith(",")


def _is_bracketed_examples(text: str, group: Sequence[Name]) -> bool:
    """ "A practice system (Dentrix, Open Dental)": a bare list in brackets names examples."""
    if not group[1:]:
        return False
    before = _before(text, group[0].start)
    return (
        before.endswith("(")
        and not _ONE_OF_BEFORE.search(before)
        and text[group[-1].end :].lstrip().startswith(")")
        and all(_COMMA.fullmatch(_between(text, a.end, b.start)) for a, b in pairwise(group))
    )


def shows_more_choices(text: str, group: Sequence[Name]) -> bool:
    """Whether the posting offers something in place of these that they do not hold."""
    before = _before(text, group[0].start)
    return (
        _closing(text, group[-1].end) == "or"
        or _ANOTHER_BEFORE.search(before) is not None
        or _EXAMPLES_BEFORE.search(before) is not None
        or _is_one_of_more(text, group)
        or _is_bracketed_examples(text, group)
        or any(
            _AN_ITEM_BETWEEN.match(_between(text, first.end, second.start))
            for first, second in pairwise(group)
        )
    )


def under_a_shared_head(text: str, written: str, first: Name) -> tuple[int, int] | None:
    """Where "Biochemistry" stands, for a "BSc in Biochemistry" in "BSc in Biology, Biochemistry".

    The words before it must open `first`, and it must be a whole item of the list `first` starts.
    """
    words = written.split()
    opening = folded(" ".join(text[first.start : first.end].split()))
    tails = {
        folded(" ".join(words[cut:]))
        for cut in range(1, len(words))
        if opening.startswith(folded(" ".join(words[:cut])) + " ")
    }
    if not tails:
        return None
    rest = _rest_of_sentence(text, first.end)
    bounds = [(found.start(), found.end()) for found in _LIST_SEPARATOR.finditer(rest)]
    if not bounds or rest[: bounds[0][0]].strip():
        return None
    ends = [*(start for start, _ in bounds[1:]), len(rest)]
    for (_, start), end in zip(bounds, ends, strict=True):
        item = rest[start:end].strip()
        if item in tails:
            found = first.end + rest.index(item, start)
            return found, found + len(item)
        if len(item.split()) > _ITEM_WORDS:
            break
    return None


def under_a_shared_tail(text: str, written: str, last: Name) -> tuple[int, int] | None:
    """Where "BLS" stands, for a "BLS certification" in "BLS and ACLS certification".

    The words after it must close `last`, and it must be a whole item of the list `last` ends.
    """
    words = written.split()
    closing = folded(" ".join(text[last.start : last.end].split()))
    heads = {
        folded(" ".join(words[:cut]))
        for cut in range(1, len(words))
        if closing.endswith(" " + folded(" ".join(words[cut:])))
    }
    if not heads:
        return None
    before = _before(text, last.start)
    bounds = [(found.start(), found.end()) for found in _LIST_SEPARATOR.finditer(before)]
    if not bounds or before[bounds[-1][1] :].strip() not in ("", "a", "an", "the"):
        return None
    starts = [0, *(end for _, end in bounds)]
    for (end, _), start in reversed(list(zip(bounds, starts, strict=False))):
        item = BULLET.sub("", before[start:end].strip(), count=1)
        for head in heads:
            lead = item.removesuffix(head).split()
            if item == head or (item.endswith(" " + head) and lead[-1] in _LEAD_INS):
                found = last.start - len(before) + before.rindex(head, start, end)
                return found, found + len(head)
        if len(item.split()) > _ITEM_WORDS:
            break
    return None
