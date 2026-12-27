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

    def proof(self, words: Iterable[str], names: Sequence[WordSet]) -> Proof | None:
        """A written name that itself shows another meaning leaves its word without proof."""
        rows = (
            self.listed.get(word, WordProof(word=word))
            for word in words
            if word not in self.unprovable
        )
        proven = tuple(row for row in rows if not _holds_any(names, row.unless))
        return Proof(wording=self.wording, words=proven) if proven else None


def _holds_any(texts: Sequence[WordSet], phrases: Sequence[WordSet]) -> bool:
    return any(
        text[start : start + len(phrase)] == phrase
        for phrase in phrases
        for text in texts
        for start in range(len(text))
    )


async def read_proof_rules(session: AsyncSession, table: SkillSpellings) -> ProofRules:
    entries = dict(table.wording)
    texts = tuple(
        dict.fromkeys(
            chain(
                chain.from_iterable(entries.values()),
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

    listed = (
        WordProof(
            word=one_word(row.word),
            listed=True,
            company=read(row.company),
            unless=read(row.unless),
            not_right_after=tuple(map(one_word, row.not_right_after)),
            not_right_before=tuple(map(one_word, row.not_right_before)),
        )
        for row in table.listed
    )
    return ProofRules(
        wording=Wording[WordSet].model_validate({name: read(it) for name, it in entries.items()}),
        listed={proof.word: proof for proof in listed},
        unprovable=frozenset(map(one_word, table.unprovable)),
    )
