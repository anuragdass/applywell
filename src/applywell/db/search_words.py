import re
from collections.abc import Sequence
from typing import Final

from sqlalchemy import (
    ColumnElement,
    SQLColumnExpression,
    TableValuedAlias,
    Text,
    func,
    literal,
    literal_column,
    select,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

# The generated columns keep the result: a change here needs a migration that generates them again.
_UNSEEN: Final = r"[\u0300-\u036f\u00ad\u200b-\u200f\u2060-\u2064\ufe00-\ufe0f\ufeff'\u2019\u02bc]"
_PLAIN_LETTERS: Final = ("\u00f8\u0142\u0111\u0127\u0131", "oldhi")
_SEPARATORS: Final = (
    r"[\u0001-\u002f\u003a-\u0040\u005b-\u0060\u007b-\u00bf\u00d7\u00f7\u060c\u061b\u061f\u06d4"
    r"\u0964\u0965\u2000-\u2bff\u3000-\u303f\u30fb\ufe10-\ufe6f\U0001f000-\U0001faff]+"
)
_NAMES_WITH_SIGNS: Final = (
    (r"\m([a-z])\.(?=[a-z]\M)", r"\1"),
    (r"\mr ?& ?d\M", " rnd "),
    (r"\+\+", "pp "),
    (r"\m([cfj])#", r"\1sharp "),
    (r"\.net\M", " dotnet"),
    (r"\mgo[- ]to[- ]market\M", " gtm "),
    ("&", " and "),
)
_SINGULARS: Final = (
    (r"\m([a-z]{2,})ies?\M", r"\1y"),
    (r"\m(bus|[a-z]{2,}(ch|sh|x|ss))es?\M", r"\1"),
    (r"\m(?!news\M)([a-z]{2,}[a-rt-z])s\M", r"\1"),
)
_PHRASE_ENDS: Final = (
    r"[.!?;:](?=\s+\S)|[\u2022\u2023\u25aa\u25cf\u25e6|]|\n\s*\n|\n\s*[-*\u00b7\u2013]\s"
)
# No word anyone writes: it takes a position, so no phrase matches across the end it marks.
_PHRASE_END: Final = " qqend "
_ENDS_AROUND: Final = re.compile(
    rf"^(?:{_PHRASE_END.strip()}(?: |$))+|(?: {_PHRASE_END.strip()})+$"
)
_SPELLED_APART: Final = (
    (r"(https?://|www\.)\S+|\S+@\S+\.[a-z]+", " "),
    (r"([a-z0-9])\.js\M", r"\1js"),
    # Not "cpp" as in titles: in a post that is also a security or payroll certificate.
    (r"\mc\+\+", " c plus plus "),
    (r"\mjava[- ]script\M", "javascript"),
    (r"\me[- ]mail\M", "email"),
    (r"\mno[- ]sql\M", "nosql"),
    (r"(\d) ?ml\M", r"\1 millilitre"),
)
# A tsvector over one megabyte is refused, which would fail the save of a whole job board.
_MOST_SEARCHED: Final = 100_000
_MOST_READ: Final = 50_000
# NFKD is quadratic, and cannot be cancelled, over combining marks: an unseen joiner ends each run.
_LONG_RUN: Final = r"([^\u0001-\u007f]{30})"
_GRAPHEME_JOINER: Final = 0x34F
_LEGAL_ENDINGS: Final = (
    "inc|incorporated|ltd|limited|pvt|private|pte|pty|llc|llp|lp|plc|corp|corporation|co|company"
    "|gmbh"
)
# A dot joins the letters around it, unless one legal ending is written against the next.
_DOT_BETWEEN_ENDINGS: Final = (
    rf"\m(p|co|inc|corp|pvt|private|pte|pty|ltd)\.(?=[\s,()]*({_LEGAL_ENDINGS}|l\.l\.[cp])\M)",
    r"\1 ",
)
_COMPANY_ENDINGS: Final = rf"( +(and +)?(p +(ltd|limited)|{_LEGAL_ENDINGS}))+$"


def title_words(text: SQLColumnExpression[str]) -> ColumnElement[list[str]]:
    words = _words(_folded(text))
    return func.string_to_array(words, " ", type_=ARRAY(Text))


def search_words(text: SQLColumnExpression[str]) -> ColumnElement[str]:
    joiner = literal(r"\1", Text).concat(func.chr(_GRAPHEME_JOINER))
    read = func.left(text, _MOST_READ, type_=Text)
    bounded = func.regexp_replace(read, _LONG_RUN, joiner, "g", type_=Text)
    marked = _replaced(_folded(bounded), *_SPELLED_APART, (_PHRASE_ENDS, _PHRASE_END))
    return func.left(_words(marked), _MOST_SEARCHED, type_=Text)


def company_key(name: SQLColumnExpression[str]) -> ColumnElement[str]:
    words = _replaced(
        _folded(name), _DOT_BETWEEN_ENDINGS, (r"\.", ""), ("&", " and "), (_SEPARATORS, " ")
    )
    return _replaced(func.btrim(words), (_COMPANY_ENDINGS, ""))


async def read_title_words(
    session: AsyncSession, texts: Sequence[str]
) -> tuple[tuple[str, ...], ...]:
    given = _each(texts)
    rows = await session.scalars(select(title_words(given.c.value)).order_by(given.c.position))
    return tuple(tuple(words) for words in rows)


async def read_search_words(
    session: AsyncSession, texts: Sequence[str]
) -> tuple[tuple[str, ...], ...]:
    given = _each(texts)
    rows = await session.scalars(select(search_words(given.c.value)).order_by(given.c.position))
    # A list sign around a name ends no phrase within it.
    return tuple(tuple(_ENDS_AROUND.sub("", words).split()) for words in rows)


async def read_company_keys(session: AsyncSession, names: Sequence[str]) -> tuple[str, ...]:
    keys = await session.scalars(select(company_key(_each(names).c.value)))
    return tuple(key for key in keys if key)


def _words(folded: SQLColumnExpression[str]) -> ColumnElement[str]:
    words = _replaced(folded, *_NAMES_WITH_SIGNS, (_SEPARATORS, " "), *_SINGULARS)
    return func.btrim(words, type_=Text)


def _each(texts: Sequence[str]) -> TableValuedAlias:
    unnested = func.unnest(literal(list(texts), ARRAY(Text)))
    return unnested.table_valued("value", with_ordinality="position").render_derived()


def _folded(text: SQLColumnExpression[str]) -> ColumnElement[str]:
    decomposed = func.normalize(text, literal_column("NFKD"), type_=Text)
    seen = _replaced(decomposed, (_UNSEEN, ""))
    return func.translate(func.lower(seen), *_PLAIN_LETTERS, type_=Text)


def _replaced(
    text: SQLColumnExpression[str], first: tuple[str, str], *changes: tuple[str, str]
) -> ColumnElement[str]:
    replaced: ColumnElement[str] = func.regexp_replace(text, *first, "g", type_=Text)
    for pattern, replacement in changes:
        replaced = func.regexp_replace(replaced, pattern, replacement, "g", type_=Text)
    return replaced
