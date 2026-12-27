"""How a posting proves a skill's word that could also mean something else."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain

from sqlalchemy.ext.asyncio import AsyncSession

from applywell.db.search_words import read_search_words
from applywell.schemas.open_jobs import WordSet
from applywell.schemas.skills import Proof, SkillSpellings, Wording, WordProof


@dataclass(frozen=True, slots=True)
class ProofRules:
    """The tables, as the words a posting is searched by."""

    wording: Wording[WordSet]
    listed: Mapping[str, WordProof]
    unprovable: frozenset[str]
    asked_at_employer: tuple[WordSet, ...]

    def proof_at_employer(self, words: Iterable[str], names: Sequence[WordSet]) -> Proof | None:
        """What proves a name in its own employer's posting: it stands among other skills, or is
        asked for, wherever the sentence ends."""
        proof = self.proof(words, names)
        if proof is None:
            return None
        asked = {"listed": True, "asked": self.asked_at_employer}
        rows = tuple(row.model_copy(update=asked) for row in proof.words)
        return proof.model_copy(update={"words": rows})

    def proof(self, words: Iterable[str], names: Sequence[WordSet]) -> Proof | None:
        """A written name that itself shows another meaning leaves its word without proof."""
        rows = (
            self.listed.get(word, WordProof(word=word))
            for word in words
            if word not in self.unprovable
        )
        proven = tuple(row for row in rows if not _holds_any(names, row.unless))
        return Proof(wording=self.wording, words=proven) if proven else None


def _with_article(phrases: Sequence[str]) -> tuple[str, ...]:
    return tuple(f"{phrase}{article}" for phrase in phrases for article in ("", " the"))


def _holds_any(texts: Sequence[WordSet], phrases: Sequence[WordSet]) -> bool:
    return any(
        text[start : start + len(phrase)] == phrase
        for phrase in phrases
        for text in texts
        for start in range(len(text))
    )


async def read_proof_rules(session: AsyncSession, table: SkillSpellings) -> ProofRules:
    entries = dict(table.wording)
    either = tuple(f"{asking} {linking}" for asking in table.asking for linking in table.linking)
    asked_of_repeated = _with_article((*either, *table.asking_repeated))
    asked_at_employer = _with_article((*either, *table.asking_employer))
    texts = tuple(
        dict.fromkeys(
            chain(
                chain.from_iterable(entries.values()),
                asked_of_repeated,
                asked_at_employer,
                table.repeated,
                table.unprovable,
                *(
                    (
                        row.word,
                        *row.company,
                        *row.unless,
                        *row.not_right_after,
                        *row.not_right_before,
                    )
                    for row in table.listed
                ),
            )
        )
    )
    words = dict(zip(texts, await read_search_words(session, texts), strict=True))

    def read(phrases: Sequence[str]) -> tuple[WordSet, ...]:
        return tuple(words[phrase] for phrase in phrases)

    def one_word(text: str) -> str:
        (word,) = words[text]
        return word

    listed = {
        one_word(row.word): WordProof(
            word=one_word(row.word),
            listed=True,
            company=read(row.company),
            unless=read(row.unless),
            not_right_after=tuple(map(one_word, row.not_right_after)),
            not_right_before=tuple(map(one_word, row.not_right_before)),
        )
        for row in table.listed
    }
    asked = read(asked_of_repeated)
    listed.update(
        {
            word: WordProof(word=word, listed=True, asked=asked)
            for word in map(one_word, table.repeated)
        }
    )
    return ProofRules(
        wording=Wording[WordSet].model_validate({name: read(it) for name, it in entries.items()}),
        listed=listed,
        unprovable=frozenset(map(one_word, table.unprovable)),
        asked_at_employer=read(asked_at_employer),
    )
