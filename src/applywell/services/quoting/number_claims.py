"""Whether a text says of its numbers what its source says: how much, of what, and for what."""

import re
import tomllib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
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
    def all_before(self) -> frozenset[str]:
        return frozenset().union(*self.before)


def changes_a_number(text: str, source: str) -> bool:
    """Whether a number of the text is not in the source, or says something else there."""
    if not _names_with_digits(text) <= _names_with_digits(source):
        return True
    pieces, known = _pieces(text), _claims(_pieces(source))
    if len(pieces) == 1 and isinstance(pieces[0], _Number):
        # The question says what a number alone counts.
        [alone] = _claims(pieces)
        return not any((one.value, one.unit) == (alone.value, alone.unit) for one in known)
    return not all(any(_same(claim, one, known) for one in known) for claim in _claims(pieces))


def keeps_all_numbers(text: str, original: str) -> bool:
    """Whether the text has the numbers of the original, each as often and with its meaning."""
    if changes_a_number(text, original):
        return False
    said, wanted = (sorted(one.value for one in _claims(_pieces(one))) for one in (text, original))
    return said == wanted and _names_with_digits(text) == _names_with_digits(original)


def _same(claim: _Claim, one: _Claim, known: Sequence[_Claim]) -> bool:
    if (claim.value, claim.unit, claim.counted, claim.how_often) != (
        one.value,
        one.unit,
        one.counted,
        one.how_often,
    ):
        return False
    if claim.month and claim.month != one.month:
        return False
    if not claim.is_a_year and (
        claim.limits != one.limits
        or (claim.direction and one.direction and claim.direction != one.direction)
    ):
        return False
    others = [other for other in known if other.value != one.value and _are_alike(other, one)]
    return not any(_belongs_to(other, claim, one) for other in others)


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
            told, in_one_sentence = _parts_before(pieces[:position])
            if not told and in_one_sentence and claims:
                told = claims[-1].before
            claims.append(_claim(piece, pieces[:position], pieces[position + 1 :], told))
    return tuple(claims)


def _claim(
    number: _Number,
    before: Sequence[_Piece],
    after: Sequence[_Piece],
    told: tuple[frozenset[str], ...],
) -> _Claim:
    near = tuple(_words_right_before(before))
    last = before[-1] if before else None
    counted, how_often, rest = _what_it_counts(after)
    return _Claim(
        value=number.value,
        unit=(number.lead, number.suffix),
        limits=frozenset(_KNOWN.limits[word] for word in near if word in _KNOWN.limits),
        direction=next((word for word in near if word in _KNOWN.directions), ""),
        month=_KNOWN.months.get(last.text, "") if isinstance(last, _Word) else "",
        counted=counted,
        how_often=how_often,
        before=told,
        after=tuple(_words_until_a_number(rest)),
    )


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
            case _Word(text=text) as word if word.tells and text not in _KNOWN.how_often:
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
