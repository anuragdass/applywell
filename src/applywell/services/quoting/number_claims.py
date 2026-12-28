"""Whether a text says of its numbers what its source says: how much, of what, and for what."""

import re
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from importlib.resources import files
from typing import Final

from applywell.schemas.number_words import NumberWords
from applywell.services.comparable_text import fold

_PIECE: Final = re.compile(
    r"(?P<lead>(?:(?<!\w)[-~<>≤≥±])?[$€£¥₹]?)\s?(?<![^\W_])(?P<digits>\d+(?:[.,]\d+)*)"
    r"(?P<suffix>(?:\s?%|[^\W\d_]+)?\+?)"
    r"|(?P<word>[^\W_]+(?:['.][^\W_]+)*)"
    r"|(?P<end>[.!?](?=\s|$)|\n)|(?P<pause>[,;:()])"
)
_CALENDAR_YEAR: Final = re.compile(r"(?:19|20)\d\d")
_KNOWN: Final = NumberWords.model_validate(
    tomllib.loads(files(__package__).joinpath("number_words.toml").read_text(encoding="utf-8"))
)
_BEFORE_A_NUMBER: Final = frozenset(
    (*_KNOWN.limits, *_KNOWN.directions, "at", "than", "the", "a", "of")
)
_SAYS_NOTHING: Final = frozenset(("full", "whole", "of", "the"))
_NEVER_COUNTED: Final = _KNOWN.nothing_of.union(_KNOWN.how_often)


@dataclass(frozen=True, slots=True)
class _Word:
    text: str

    @property
    def tells(self) -> bool:
        return self.text not in _KNOWN.links and self.text not in _KNOWN.months


@dataclass(frozen=True, slots=True)
class _Number:
    value: tuple[str, ...]
    lead: str = ""
    suffix: str = ""


@dataclass(frozen=True, slots=True)
class _Break:
    ends_the_sentence: bool


type _Piece = _Word | _Number | _Break


@dataclass(frozen=True, slots=True)
class _Claim:
    value: tuple[str, ...]
    unit: tuple[str, str]
    limits: frozenset[str]
    direction: str
    month: str
    counted: str
    """What stands right behind the number, such as "clients"."""
    how_often: str
    is_for_each: bool
    is_modest: bool
    """Whether the person only helped, tried or asked."""
    follows_on: bool
    """Whether nothing but "and" stands between it and the number before."""
    near: frozenset[str]
    """Every word of its part of the sentence."""
    before: tuple[frozenset[str], ...]
    """The words of each part of the sentence, the nearest part first, back to the last number."""
    after: tuple[str, ...]

    @property
    def is_a_year(self) -> bool:
        return (
            len(self.value) == 1
            and not (self.counted or any(self.unit))
            and _CALENDAR_YEAR.fullmatch(self.value[0]) is not None
        )

    @property
    def is_measured(self) -> bool:
        return any(self.unit) or self.counted in _KNOWN.measures

    @property
    def meant_as(self) -> str:
        """Its direction, also where only the verb tells: "cut 5 minutes" is a cut by 5."""
        return self.direction or ("by" if self.near & (_KNOWN.rises | _KNOWN.falls) else "")

    @property
    def all_before(self) -> frozenset[str]:
        return frozenset().union(*self.before)


@dataclass(frozen=True, slots=True)
class _List:
    """Numbers side by side, such as "200 and 50", or one alone, with the words around them."""

    values: tuple[tuple[str, ...], ...]
    before: tuple[str, ...]
    after: tuple[str, ...]


def changes_a_number(text: str, source: str) -> bool:
    """Whether a number of the text is not in the source, or says something else there."""
    if not _names_with_digits(text) <= _names_with_digits(source):
        return True
    pieces, source_pieces = _pieces(text), _pieces(source)
    known = _claims(source_pieces)
    if len(pieces) == 1 and isinstance(pieces[0], _Number):
        # The question says what a number alone counts.
        [alone] = _claims(pieces)
        return not any((one.value, one.unit) == (alone.value, alone.unit) for one in known)
    if not all(any(_same(claim, one, known) for one in known) for claim in _claims(pieces)):
        return True
    if _says_what_was_denied(pieces, source_pieces):
        return True
    said = _lists(pieces)
    lists = (one for one in _lists(source_pieces) if len(set(one.values)) > 1)
    return any(_mixes_up(one, listed) for listed in lists for one in said)


def keeps_all_numbers(text: str, original: str) -> bool:
    """Whether the text has the numbers of the original, each as often and with its meaning."""
    if changes_a_number(text, original):
        return False
    said, wanted = (sorted(one.value for one in _claims(_pieces(one))) for one in (text, original))
    return said == wanted and _names_with_digits(text) == _names_with_digits(original)


def _says_what_was_denied(said: Sequence[_Piece], source: Sequence[_Piece]) -> bool:
    """Such as "with errors" for "without errors". Leaving it out altogether is fine."""
    if not any(isinstance(piece, _Number) for piece in said):
        return False
    stated, denied = _stated_and_denied(said)
    source_stated, source_denied = _stated_and_denied(source)
    return bool(stated & source_denied - source_stated or denied & source_stated - source_denied)


def _stated_and_denied(pieces: Sequence[_Piece]) -> tuple[frozenset[str], frozenset[str]]:
    stated, denied = set[str](), set[str]()
    is_denied = False
    for piece in pieces:
        match piece:
            case _Break():
                is_denied = False
            case _Word(text=text) if text in _KNOWN.nothing_of:
                is_denied = True
            case _Word(text=text) if piece.tells:
                (denied if is_denied else stated).add(text.removesuffix("s"))
            case _Word(text=text):
                is_denied = is_denied and text in _KNOWN.still_denied
            case _:
                pass
    return frozenset(stated), frozenset(denied)


def _same(claim: _Claim, one: _Claim, known: Sequence[_Claim]) -> bool:
    if _what_it_says(claim) != _what_it_says(one) or _is_turned_round(claim, one):
        return False
    if claim.month and claim.month != one.month:
        return False
    if not claim.is_a_year and (claim.limits != one.limits or not _goes_the_same_way(claim, one)):
        return False
    others = [other for other in known if other.value != one.value and _are_alike(other, one)]
    return not any(_belongs_to(other, claim, one) for other in others)


def _what_it_says(claim: _Claim) -> tuple[object, ...]:
    return (claim.value, claim.unit, claim.counted, claim.how_often, claim.is_for_each)


def _goes_the_same_way(claim: _Claim, one: _Claim) -> bool:
    if not claim.is_measured:
        return not (claim.direction and one.direction) or claim.direction == one.direction
    if claim.meant_as == one.meant_as:
        return True
    return not (claim.meant_as and one.meant_as) and claim.direction != "by"


def _is_turned_round(claim: _Claim, one: _Claim) -> bool:
    """Whether the words near the claim say the opposite, as in "Met 3 of 10" for "Missed 3 of 10",
    or more, as in "Won 5 grants" for "Applied to 5 grants"."""
    if bool(claim.near & _KNOWN.denials) != bool(one.near & _KNOWN.denials):
        return True
    if one.is_modest and not (claim.near | claim.all_before).union(claim.after) & _KNOWN.modest:
        return True
    return any(
        claim.near & side and one.near & other and not one.near & side
        for side, other in _KNOWN.sides
    )


def _mixes_up(said: _List, listed: _List) -> bool:
    """Whether the numbers of a list, or what they are for, stand in another order."""
    if not set(said.values) & set(listed.values):
        return False
    if len(said.values) == 1:
        # Which of the names behind the list this number is for, the source alone can tell.
        return len(listed.after) > 1 and bool({*said.before, *said.after} & {*listed.after})
    return not (
        _in_one_order(said.values, listed.values)
        and _in_one_order(said.before + said.after, listed.before + listed.after)
    )


def _in_one_order[ItemT](first: Sequence[ItemT], second: Sequence[ItemT]) -> bool:
    shared = set(first) & set(second)
    ordered = [
        list(dict.fromkeys(one for one in each if one in shared)) for each in (first, second)
    ]
    return ordered[0] == ordered[1]


def _are_alike(one: _Claim, other: _Claim) -> bool:
    return (one.unit, one.counted, one.is_a_year) == (other.unit, other.counted, other.is_a_year)


def _belongs_to(other: _Claim, claim: _Claim, one: _Claim) -> bool:
    """Whether the words around the claim are those of another number of the same kind."""
    before = claim.before[0] if claim.before else frozenset[str]()
    if before & other.all_before - one.all_before:
        return True
    return bool(claim.counted) and bool(set(claim.after[:1]) & set(other.after) - set(one.after))


def _names_with_digits(text: str) -> frozenset[str]:
    """Such as EC2 and B2B, whose digits count nothing."""
    words = (one.text for one in _pieces(text) if isinstance(one, _Word))
    return frozenset(word for word in words if any(letter.isdigit() for letter in word))


def _pieces(text: str) -> tuple[_Piece, ...]:
    pieces: list[_Piece] = []
    end = 0
    folded = fold(text)
    for match in _PIECE.finditer(folded):
        piece = _read(match)
        gap = folded[end : match.start()]
        end = match.end()
        if isinstance(piece, _Number) and pieces and not gap.strip(" -"):
            piece = _joined(pieces, piece)
        pieces.append(piece)
    return tuple(pieces)


def _read(match: re.Match[str]) -> _Piece:
    if digits := match["digits"]:
        return _Number((digits,), match["lead"], match["suffix"].strip())
    if word := match["word"]:
        value = _KNOWN.values.get(word)
        return _Number((value,)) if value else _Word(word)
    return _Break(ends_the_sentence=match["end"] is not None)


def _joined(pieces: list[_Piece], number: _Number) -> _Number:
    """With what stands before it: "3 million", "two hundred and fifty", "5-10" or "INR 5"."""
    match pieces:
        case [*_, _Number(value=(*_, large)), _Word(text="and")] if large in _KNOWN.scales:
            pieces.pop()
        case [*_, _Word(text=currency)] if currency in _KNOWN.currencies:
            pieces.pop()
            return _Number(number.value, currency, number.suffix)
    match pieces:
        case [*_, _Number() as first]:
            pieces.pop()
            return _Number(
                first.value + number.value,
                first.lead or number.lead,
                f"{first.suffix}{number.suffix}",
            )
    return number


def _claims(pieces: Sequence[_Piece]) -> tuple[_Claim, ...]:
    claims: list[_Claim] = []
    for position, piece in enumerate(pieces):
        if isinstance(piece, _Number):
            last = claims[-1] if claims else None
            claims.append(_claim(piece, pieces[:position], pieces[position + 1 :], last))
    return tuple(claims)


def _claim(
    number: _Number, before: Sequence[_Piece], after: Sequence[_Piece], last: _Claim | None
) -> _Claim:
    told, in_one_sentence = _parts_before(before)
    previous = last if in_one_sentence else None
    near = tuple(_words_right_before(before))
    month = before[-1] if before else None
    counted, how_often, rest = _what_it_counts(after)
    direction = next((word for word in near if word in _KNOWN.directions), "")
    # "30 minutes from the build" is a cut by 30, never one to 30.
    if not direction and rest and _is_word(rest[0], _KNOWN.takes_away):
        direction = "by"
    unit = (number.lead, number.suffix)
    words_between = {word.removesuffix("s") for part in told for word in part}
    direct = next(
        (word for word in _words_of_a_part(reversed(before)) if word not in _BEFORE_A_NUMBER), ""
    )
    around = {*_part_right_before(before), *_words_of_a_part(after)}
    everything = frozenset(around if told or previous is None else around | previous.near)
    return _Claim(
        value=number.value,
        unit=unit,
        limits=frozenset(_KNOWN.limits[word] for word in near if word in _KNOWN.limits),
        direction=direction,
        month=_KNOWN.months.get(month.text, "") if isinstance(month, _Word) else "",
        counted=counted,
        how_often=how_often,
        is_for_each=_is_for_each(before, rest),
        follows_on=previous is not None
        and previous.unit == unit
        and previous.counted in ("", counted)
        and words_between <= {previous.counted},
        is_modest=bool(everything & (_KNOWN.modest - ({direct} & _KNOWN.modest_before_a_verb))),
        near=_with_what_improving_does(everything),
        before=told if told or previous is None else previous.before,
        after=tuple(_words_until_a_number(rest)),
    )


def _with_what_improving_does(near: frozenset[str]) -> frozenset[str]:
    if not near & _KNOWN.improves:
        return near
    return near | {"reduced" if near & _KNOWN.better_when_less else "increased"}


def _is_for_each(before: Sequence[_Piece], rest: Sequence[_Piece]) -> bool:
    return any(word in _KNOWN.shares for word in _part_right_before(before)) or (
        bool(rest) and _is_word(rest[0], _KNOWN.shares)
    )


def _lists(pieces: Sequence[_Piece]) -> tuple[_List, ...]:
    positions = [place for place, piece in enumerate(pieces) if isinstance(piece, _Number)]
    lists: list[_List] = []
    for position, claim in zip(positions, _claims(pieces), strict=True):
        if claim.follows_on:
            lists[-1] = replace(
                lists[-1], values=(*lists[-1].values, claim.value), after=claim.after
            )
        else:
            before = tuple(_words_until_a_number(pieces[:position][::-1]))[::-1]
            lists.append(_List((claim.value,), before, claim.after))
    return tuple(lists)


def _part_right_before(before: Sequence[_Piece]) -> Iterator[str]:
    """Without a "not" that stands at the number itself, as in "20 minutes and not 3 hours"."""
    words = _words_of_a_part(reversed(before))
    first = next(words, None)
    if first is not None and first != "not":
        yield first
    yield from words


def _words_of_a_part(pieces: Iterable[_Piece]) -> Iterator[str]:
    for piece in pieces:
        if not isinstance(piece, _Word) or piece.text == "and":
            return
        yield piece.text


def _words_right_before(before: Sequence[_Piece]) -> Iterator[str]:
    for piece in reversed(before):
        if not isinstance(piece, _Word) or piece.text not in _BEFORE_A_NUMBER:
            return
        yield piece.text


def _parts_before(before: Sequence[_Piece]) -> tuple[tuple[frozenset[str], ...], bool]:
    """The parts that say something, and whether another number stands before them."""
    parts: list[set[str]] = [set()]
    for piece in reversed(before):
        match piece:
            case _Number():
                return tuple(frozenset(part) for part in parts if part), True
            case _Break(ends_the_sentence=True):
                break
            case _Break() | _Word(text="and"):
                parts.append(set())
            case _Word(text=text) if piece.tells:
                parts[-1].add(text)
            case _:
                pass
    return tuple(frozenset(part) for part in parts if part), False


def _what_it_counts(after: Sequence[_Piece]) -> tuple[str, str, Sequence[_Piece]]:
    position = 0
    while position < len(after) and _is_word(after[position], _SAYS_NOTHING):
        position += 1
    counted = ""
    if position < len(after):
        match after[position]:
            case _Word(text=text) as word if word.tells and text not in _NEVER_COUNTED:
                counted = text.removesuffix("s")
                position += 1
    match after[position : position + 2]:
        case [_Word(text=often), *_] if often in _KNOWN.how_often:
            return counted, _KNOWN.how_often[often], after[position + 1 :]
        case [_Word(text=each), _Word(text=period)] if each in _KNOWN.for_each:
            return counted, period, after[position + 2 :]
        case [_Word(text=each), _Number(value=(period,))] if each in _KNOWN.for_each:
            return counted, period, after[position + 2 :]
    return counted, "", after[position:]


def _is_word(piece: _Piece, words: frozenset[str]) -> bool:
    return isinstance(piece, _Word) and piece.text in words


def _words_until_a_number(after: Sequence[_Piece]) -> Iterator[str]:
    for piece in after:
        match piece:
            case _Number() | _Break(ends_the_sentence=True):
                return
            case _Word(text=text) if piece.tells:
                yield text
            case _:
                pass
