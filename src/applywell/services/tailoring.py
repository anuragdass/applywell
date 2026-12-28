"""Fits a resume to a job without changing what it says.

The model puts first what the job asks for and may reword points. Code refuses a rewording that
changes a number or what it counts, states what was denied, claims a larger role or adds a word
that is not the equal of one in the original. A second call then has to find that it claims
nothing new. What fails either check keeps the person's own words.
"""

import secrets
from collections.abc import Iterator, Sequence
from itertools import groupby
from typing import Final
from uuid import UUID

from applywell.chains.tailoring import review_rewordings_chain, tailor_resume_chain
from applywell.config import Settings
from applywell.schemas.career import HIGHLIGHT_MAX_LENGTH, Job, Skill
from applywell.schemas.profile import ConfirmedFact
from applywell.schemas.requirements import PostingRequirements, Requirement
from applywell.schemas.tailoring import Rewording, Tailoring
from applywell.schemas.tailoring_draft import TailoringDraft
from applywell.services.career_dates import latest_first
from applywell.services.claimed_role import claims_a_larger_role
from applywell.services.quoting.denials import turns_a_denial_round
from applywell.services.quoting.instructions import POSTING_ORDERS, find_orders
from applywell.services.quoting.new_claims import adds_a_claim
from applywell.services.quoting.number_claims import keeps_all_numbers
from applywell.services.quoting.word_proof import adds_a_number_or_name, words_of
from applywell.services.written_requirement import written_requirement

_MOST_GROWTH: Final = 1.3
# "Mentored" and "mentoring" begin alike. A shorter word is too often one that means nothing alone.
_STEM_LETTERS: Final = 5
_HYPHENS: Final = str.maketrans(dict.fromkeys("\u2010\u2011", "-"))

type _Point = tuple[UUID, str]


async def tailor(
    title: str,
    asked: PostingRequirements,
    facts: Sequence[ConfirmedFact],
    *,
    settings: Settings,
) -> Tailoring:
    """Without points or requirements there is nothing to fit, and the model is not asked."""
    wanted = [
        one
        for one in asked.requirements
        if not find_orders(written_requirement(one), POSTING_ORDERS)
    ]
    points = _points(facts, max_bytes=settings.application_facts_max_bytes)
    skills = [fact for fact in facts if isinstance(fact.value, Skill)]
    if not wanted or not (points or skills) or find_orders(title, POSTING_ORDERS):
        return Tailoring()
    draft = await tailor_resume_chain(settings).ainvoke(
        {
            "job": "\n".join((f"Job title: {title}", *map(written_requirement, wanted))),
            "points": _numbered([text for _, text in points]),
            "skills": _numbered([one.value.name for one in skills if isinstance(one.value, Skill)]),
            "nonce": secrets.token_hex(8),
        }
    )
    return Tailoring(
        first_points=tuple(_named(points, draft.points_first)),
        first_skills=tuple(skill.id for skill in _named(skills, draft.skills_first)),
        rewordings=await _true_ones(tuple(_possible(draft, points, wanted)), settings),
    )


def _points(facts: Sequence[ConfirmedFact], *, max_bytes: int) -> tuple[_Point, ...]:
    """Those of the latest jobs, as far as there is room."""
    chosen: list[_Point] = []
    for fact in latest_first(facts):
        if not isinstance(fact.value, Job):
            continue
        for text in fact.value.highlights:
            max_bytes -= len(text.encode())
            if max_bytes < 0:
                return tuple(chosen)
            chosen.append((fact.id, text))
    return tuple(chosen)


def _numbered(texts: Sequence[str]) -> str:
    return "\n".join(f"{number}| {text}" for number, text in enumerate(texts, 1)) or "(none)"


def _named[ItemT](items: Sequence[ItemT], numbers: Sequence[int]) -> Iterator[ItemT]:
    return (items[number - 1] for number in dict.fromkeys(numbers) if 1 <= number <= len(items))


def _possible(
    draft: TailoringDraft, points: Sequence[_Point], wanted: Sequence[Requirement]
) -> Iterator[Rewording]:
    in_order = sorted(draft.rewordings, key=lambda one: one.point)
    for number, proposed in groupby(in_order, key=lambda one: one.point):
        texts = [" ".join(one.text.translate(_HYPHENS).split()) for one in proposed]
        # A point reworded twice was not understood.
        if len(texts) > 1 or not 1 <= number <= len(points):
            continue
        job_id, original = points[number - 1]
        text = texts[0] if original.endswith(".") else texts[0].removesuffix(".")
        if _keeps_to(original, text, wanted):
            yield Rewording(job_id=job_id, original=original, text=text)


def _keeps_to(original: str, text: str, wanted: Sequence[Requirement]) -> bool:
    longest = min(HIGHLIGHT_MAX_LENGTH, round(len(original) * _MOST_GROWTH))
    if not text or text == original or len(text) > longest:
        return False
    if adds_a_number_or_name(text, original) or not keeps_all_numbers(text, original):
        return False
    if claims_a_larger_role(text, original) or turns_a_denial_round(text, original):
        return False
    if adds_a_claim(text, original):
        return False
    names = [one.name for requirement in wanted for one in requirement.any_of if one.name]
    if any(_says(text, name) and not _says(original, name) for name in names):
        return False
    return not (_stems(text) & _stems(" ".join(names))) - _stems(original)


def _says(text: str, name: str) -> bool:
    return f" {' '.join(words_of(name))} " in f" {' '.join(words_of(text))} "


def _stems(text: str) -> set[str]:
    return {word[:_STEM_LETTERS] for word in words_of(text) if len(word) >= _STEM_LETTERS}


async def _true_ones(proposed: Sequence[Rewording], settings: Settings) -> tuple[Rewording, ...]:
    if not proposed:
        return ()
    pairs = "\n\n".join(
        f"Pair {number}\nOriginal: {one.original}\nNew text: {one.text}"
        for number, one in enumerate(proposed, 1)
    )
    review = await review_rewordings_chain(settings).ainvoke({"pairs": pairs})
    said = {
        number: [one.same for one in review.verdicts if one.point == number]
        for number in range(1, len(proposed) + 1)
    }
    return tuple(one for number, one in enumerate(proposed, 1) if said[number] == [True])
