"""The query a skill's search stands for, over the words of a posting."""

from collections.abc import Sequence
from functools import reduce

from sqlalchemy import ColumnClause, ColumnElement, case, func, literal_column
from sqlalchemy.dialects.postgresql import TSQUERY

from applywell.schemas.open_jobs import WordSet
from applywell.schemas.skills import Proof, Wording, WordProof

_CONFIGURATION: ColumnClause[str] = literal_column("'simple'::regconfig")
# `search_words` puts this word where a phrase ends.
_PHRASE_END = "qqend"
# No posting holds this word.
_NO_WORD = "qqnone"


def named_by(spellings: Sequence[WordSet], proof: Proof | None) -> ColumnElement[str]:
    queries = [_phrase(words) for words in spellings]
    if proof:
        queries += [_proving(word, proof.wording) for word in proof.words]
    return reduce(lambda either, query: either.op("||")(query), queries)


def _phrase(words: WordSet) -> ColumnElement[str]:
    return func.phraseto_tsquery(_CONFIGURATION, " ".join(words), type_=TSQUERY)


def _proving(proof: WordProof, wording: Wording[WordSet]) -> ColumnElement[str]:
    alone = _phrase((proof.word,))
    proven = func.to_tsquery(_CONFIGURATION, _proof_text(proof, wording), type_=TSQUERY)
    # A word the database reads as nothing would leave its neighbours to match by themselves.
    return case((func.numnode(alone) > 0, proven), else_=alone)


def _proof_text(proof: WordProof, wording: Wording[WordSet]) -> str:
    word = _lexeme(proof.word)
    # The word is excluded by position, not by posting: "C/C++" names C. Each exclusion goes on
    # the side where Postgres keeps positions right.
    ending = word
    if proof.not_right_before:
        ending = f"({word} & !({word} <-> {_one_of(proof.not_right_before)}))"
    starting = word
    if proof.not_right_after:
        starting = f"(!{_one_of(proof.not_right_after)} <-> {word})"
    # The first way that holds ends the search of a posting: the likeliest come first.
    ways = list(_any_of(proof.company))
    if (ending, starting) != (word, word):
        # A negation must stand inside a phrase to be about one place rather than the posting.
        preceding = _one_of((*proof.not_right_after, _NO_WORD))
        ways = [f"(!{preceding} <-> {ending} & {company})" for company in ways]
    if proof.listed:
        joined = _any_of(wording.joined)
        for beside in _any_of(wording.beside):
            ways += [f"{beside} <-> {ending}", f"{starting} <-> {beside}"]
            ways += [f"{beside} <-> {join} <-> {ending}" for join in joined]
            ways += [f"{starting} <-> {join} <-> {beside}" for join in joined]
        ways += [f"{starting} <-> {after}" for after in _any_of(wording.after_listed)]
    grows = " & ".join(f"!({word} <-> {grown})" for grown in _any_of(wording.not_after))
    ways += [f"({starting} <-> {after} & {grows})" for after in _any_of(wording.after)]
    ways += [f"{end} <-> {word} <-> {_lexeme(_PHRASE_END)}" for end in _any_of(wording.end)]
    # "proficiency in writing code" names what is written, not a skill called writing.
    if not proof.word.endswith("ing"):
        ways += [f"{before} <-> {ending}" for before in _any_of(wording.before)]
        # One phrase at a time: the negation has to stand against its first word.
        invited = _one_of(tuple(word for words in wording.not_before_asked for word in words))
        ways += [f"(!{invited} <-> {_chain(words)} <-> {ending})" for words in proof.asked]
    unless = "".join(f" & !{phrase}" for phrase in _any_of(proof.unless))
    # Company words prove nothing in a posting without the word, which is also put aside here
    # before any phrase is looked for.
    return f"{word} & ({' | '.join(ways)}){unless}"


def _one_of(words: Sequence[str]) -> str:
    return f"({' | '.join(map(_lexeme, words))})"


def _any_of(phrases: Sequence[WordSet]) -> tuple[str, ...]:
    """One alternative for each length of phrase: inside a phrase, Postgres misplaces the matches
    of alternatives that differ in length."""
    by_length: dict[int, list[str]] = {}
    for words in phrases:
        by_length.setdefault(len(words), []).append(_chain(words))
    return tuple(f"({' | '.join(alike)})" for alike in by_length.values())


def _chain(words: WordSet) -> str:
    return " <-> ".join(map(_lexeme, words))


def _lexeme(word: str) -> str:
    escaped = word.replace("\\", "\\\\").replace("'", "''")
    return f"'{escaped}'"
