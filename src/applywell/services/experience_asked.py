"""Reads how many years of experience a post asks for, and says what it could not read."""

import re
from collections.abc import Iterator, Sequence
from itertools import islice

from applywell.schemas.experience import MOST_UNREAD, ExperienceAsked, ExperienceDemand
from applywell.services.experience_choices import (
    GAP_BETWEEN_OR,
    Read,
    alternative_groups,
    has_an_easier_way,
    open_choices,
    with_their_parts,
)
from applywell.services.experience_demand import (
    ASKED,
    DEGREE,
    Asking,
    asking_of,
    subject_of,
)
from applywell.services.experience_doubt import (
    NAMES_A_PART,
    Doubt,
    Unread,
    asked_for_a_level,
    asked_without_a_unit,
    doubt_of,
    level_of,
    unread_length,
)
from applywell.services.experience_figures import (
    MENTION,
    Figure,
    figure_beside,
    is_a_length,
    is_singular,
)
from applywell.services.experience_judging import (
    experience_named,
    is_plain_when_bare,
    is_proven_something_else,
    is_someone_elses,
    times_something_else,
)
from applywell.services.experience_text import PostText, Sentence, quoted

_MOST_MENTIONS = 200

_WAY_BREAK = re.compile(r"[,;]| / |\bor\b")

_A_FIRMS_HISTORY = 20

_FRESHERS_UNWANTED = re.compile(
    r"\b(?:no|not|excluding|except)\b[^.,;]{0,30}fresher|fresher[^.;]{0,30}?\b(?:not|avoid\w*)\b"
)

_FRESHERS_MEANT = re.compile(
    r"\b(?:freshers|apply|welcome|candidates?|can|may|eligible|experience|encouraged|hiring)\b"
)


def read_experience_asked(title: str, description: str) -> ExperienceAsked:
    demands: list[ExperienceDemand] = []
    doubts: list[tuple[Doubt, int | None]] = []
    unread: list[str] = []
    for_a_level: list[str] = []
    choices: list[tuple[float, float]] = []
    for text, in_title in ((title, True), (description, False)):
        post = PostText(text)
        mentions = tuple(islice(MENTION.finditer(post.low), _MOST_MENTIONS + 1))
        if len(mentions) > _MOST_MENTIONS:
            return _not_read_at_all(post, mentions[:MOST_UNREAD])
        outcomes = tuple(_outcomes(post, mentions, in_title=in_title))
        read = with_their_parts(tuple(one for one in outcomes if isinstance(one, Read)))
        for one in outcomes:
            if isinstance(one, Unread):
                unread.append(one.sentence)
                doubts.append((one.doubt, None))
        groups = tuple(alternative_groups(post.low, read, first=len(demands)))
        demands += _as_demands(read, groups)
        choices += open_choices(post.low, read, groups)
        doubts += [
            (doubt_of(post, one.sentence, one.figure, way=one.way), group)
            for one, group in zip(read, groups, strict=True)
            if one.asking.requirement == "unknown"
        ]
        for_a_level += asked_for_a_level(post)
        for sentence, doubt in asked_without_a_unit(post):
            unread.append(sentence)
            doubts.append((doubt, None))
    deciding = _deciding(demands)
    if deciding and (
        for_a_level
        or has_an_easier_way(demands, deciding)
        or any(low < deciding.minimum_years <= high for low, high in choices)
        or any(
            doubt.unsettles(deciding.minimum_years)
            for doubt, group in doubts
            if group is None or group != deciding.alternative_group
        )
    ):
        unread += [*for_a_level, deciding.evidence]
        deciding = None
    return ExperienceAsked(
        demands=tuple(demands),
        deciding=deciding,
        unread_sentences=tuple(dict.fromkeys(unread))[:MOST_UNREAD],
    )


def _not_read_at_all(post: PostText, mentions: Sequence[re.Match[str]]) -> ExperienceAsked:
    sentences = (
        quoted(post, mention.span(), post.sentence_around(*mention.span())) for mention in mentions
    )
    return ExperienceAsked(demands=(), deciding=None, unread_sentences=tuple(sentences))


def _outcomes(
    post: PostText, mentions: Sequence[re.Match[str]], *, in_title: bool
) -> Iterator[Read | Unread]:
    """Every length of time is read, left unread or proven to be something else; never dropped."""
    covered = 0
    for position, mention in enumerate(mentions):
        sentence = post.sentence_around(*mention.span())
        if mention.start() < covered:
            continue
        if not mention["unit"]:
            if outcome := _no_years(post, sentence, mention, in_title=in_title):
                yield outcome
            continue
        if not is_a_length(post.low, mention, sentence):
            continue
        following = mentions[position + 1] if position + 1 < len(mentions) else None
        if following and _is_the_low_end_of(post.low, mention, following):
            continue
        figure = figure_beside(post.low, mention, sentence)
        if is_proven_something_else(post.low, sentence, mention, figure):
            continue
        if figure:
            covered = figure.end
            yield _years(post, sentence, mention, figure, in_title=in_title)
        else:
            yield unread_length(post, sentence, mention.span())


def _is_the_low_end_of(low: str, mention: re.Match[str], following: re.Match[str]) -> bool:
    """The "1 year" of "1 year to 3 years", which is read with the figure that ends the range."""
    if not following["unit"]:
        return False
    sentence = Sentence(max(mention.start() - GAP_BETWEEN_OR, 0), following.end())
    figure = figure_beside(low, following, sentence)
    return figure is not None and figure.start < mention.start()


def _years(
    post: PostText, sentence: Sentence, mention: re.Match[str], figure: Figure, *, in_title: bool
) -> Read | Unread:
    low = post.low
    before = low[sentence.start : figure.start]
    asking = asking_of(post, sentence, figure.start, figure.end, in_title=in_title)
    named, linked = experience_named(low, sentence, mention, figure)
    unasked = figure.minimum >= _A_FIRMS_HISTORY and not ASKED.search(before)
    theirs = is_someone_elses(before, low[figure.end : sentence.end])
    if (
        unasked
        or theirs
        or not (
            named
            or (
                not (in_title and is_singular(mention))
                and (in_title or not times_something_else(low, sentence, figure))
                and is_plain_when_bare(low, sentence, figure, mention["unit"], in_title=in_title)
            )
        )
    ):
        return unread_length(post, sentence, (figure.start, figure.end), figure, theirs=theirs)
    end = linked.end() if linked else figure.end
    if linked:
        asking = asking_of(post, sentence, figure.start, end, in_title=in_title)
    clause_end = _WAY_BREAK.search(low, figure.end, sentence.end)
    clause = (
        _WAY_BREAK.split(before)[-1]
        + low[figure.start : sentence.end if not clause_end else clause_end.start()]
    )
    return Read(
        figure=figure,
        asking=asking,
        subject=subject_of(post, figure, linked, sentence),
        evidence=quoted(post, (figure.start, figure.end), sentence),
        sentence=sentence,
        way=bool(DEGREE.search(clause) or level_of(low, sentence)),
        is_part=bool(NAMES_A_PART.search(before)),
    )


def _no_years(
    post: PostText, sentence: Sentence, mention: re.Match[str], *, in_title: bool
) -> Read | Unread | None:
    """For "freshers welcome" and "no experience needed", which count no years."""
    start, end = mention.span()
    asking = Asking("required")
    if mention["fresher"]:
        around = (sentence.start, sentence.end)
        if not (in_title or _FRESHERS_MEANT.search(post.low, *around)):
            return None
        if _FRESHERS_UNWANTED.search(post.low, *around):
            return unread_length(post, sentence, (start, end))
        stated = asking_of(post, sentence, start, end, in_title=in_title)
        if stated.requirement == "preferred":
            asking = stated
    return Read(
        figure=Figure(start, end, 0.0, None),
        asking=asking,
        subject=None,
        evidence=quoted(post, (start, end), sentence),
        sentence=sentence,
        way=False,
    )


def _as_demands(read: Sequence[Read], groups: Sequence[int | None]) -> list[ExperienceDemand]:
    required = {
        group
        for one, group in zip(read, groups, strict=True)
        if group is not None and one.asking.requirement == "required"
    }
    return [
        ExperienceDemand(
            minimum_years=one.figure.minimum,
            maximum_years=one.figure.maximum,
            requirement="required"
            if group in required and one.asking == Asking("unknown")
            else one.asking.requirement,
            subject=one.subject,
            evidence=one.evidence,
            alternative_group=group,
        )
        for one, group in zip(read, groups, strict=True)
    ]


def _deciding(demands: Sequence[ExperienceDemand]) -> ExperienceDemand | None:
    ways: dict[int, list[ExperienceDemand]] = {}
    for position, demand in enumerate(demands):
        alone = -1 - position
        key = alone if demand.alternative_group is None else demand.alternative_group
        ways.setdefault(key, []).append(demand)
    easiest = [
        min(
            (demand for demand in group if demand.requirement != "preferred"),
            key=lambda demand: demand.minimum_years,
        )
        for group in ways.values()
        if any(demand.requirement == "required" for demand in group)
    ]
    decided = [demand for demand in easiest if demand.requirement == "required"]
    return max(decided, key=lambda demand: demand.minimum_years, default=None)
