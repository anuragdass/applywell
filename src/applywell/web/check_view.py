"""What the page that checks a reading shows, made from what is stored."""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import assert_never
from uuid import UUID

from applywell.schemas.career import (
    Achievement,
    CareerKind,
    CareerValue,
    Certification,
    Education,
    Job,
    Language,
    Link,
    Skill,
)
from applywell.schemas.career_facts import CareerFacts, UnusedText
from applywell.schemas.check_page import NO_RESUME, ShownState
from applywell.schemas.page_copy import UNREADABLE_WORD
from applywell.schemas.profile import Fact
from applywell.schemas.resume_facts import PartialDate
from applywell.web.check_wording import (
    ADD_WORDS,
    DOUBT_SENTENCES,
    FROM_PICTURES,
    LINK_KIND_WORDS,
    period_words,
    unkept_sentence,
    unused_sentence,
)


@dataclass(frozen=True)
class Item:
    id: UUID
    title: str = field(repr=False)
    confirmed: bool
    kind: str | None = None
    card: bool = False
    name: str = field(default="", repr=False)
    lines: tuple[str, ...] = field(default=(), repr=False)
    points: tuple[str, ...] = field(default=(), repr=False)
    address: str | None = field(default=None, repr=False)
    evidence: str | None = field(default=None, repr=False)
    doubts: tuple[str, ...] = ()
    # A word is missing, so it can only be corrected or removed.
    incomplete: bool = False
    # When the person stated it: what one form added was stated at the same moment.
    stated_at: datetime | None = None

    @property
    def element_id(self) -> str:
        return f"fact-{self.id}"

    @property
    def spoken_name(self) -> str:
        return self.name or self.title


@dataclass(frozen=True)
class Group:
    """One kind of fact. It is listed also when empty, for it can be added to."""

    key: str
    heading: str
    kind: CareerKind
    items: tuple[Item, ...]

    @property
    def add_words(self) -> str:
        return ADD_WORDS[self.kind].heading


@dataclass(frozen=True)
class CheckPage:
    look_first: tuple[Item, ...]
    groups: tuple[Group, ...]
    waiting: int
    certain: int
    certain_digest: str
    seen: str
    state: ShownState
    unkept: str | None
    unused: tuple[UnusedText, ...]
    unused_words: str | None
    from_pictures: str | None

    @property
    def items(self) -> tuple[Item, ...]:
        return (*self.look_first, *(item for group in self.groups for item in group.items))

    @property
    def doubtful(self) -> int:
        return len(self.look_first)

    def find(self, fact_id: UUID) -> Item | None:
        return next((item for item in self.items if item.id == fact_id), None)

    def group_of(self, fact_id: UUID) -> Group | None:
        return next(
            (group for group in self.groups if any(item.id == fact_id for item in group.items)),
            None,
        )

    def neighbour_of(self, fact_id: UUID) -> UUID | None:
        """The one after it, else the one before it."""
        ids = [item.id for item in self.items]
        if fact_id not in ids:
            return None
        place = ids.index(fact_id)
        around = ids[place + 1 : place + 2] or ids[max(place - 1, 0) : place]
        return around[0] if around else None


def digest_of(ids: Iterable[UUID]) -> str:
    return hashlib.sha256(",".join(sorted(map(str, ids))).encode()).hexdigest()


def latest_first(facts: Sequence[Fact]) -> tuple[Fact, ...]:
    """Current first, then by end and start. What has no date keeps its place at the end."""
    return tuple(sorted(facts, key=_recency))


def _recency(fact: Fact) -> tuple[int, int, int]:
    value = fact.value
    if not isinstance(value, Job | Education):
        return (0, 0, 0)
    current = isinstance(value, Job) and value.current
    ended = value.end or value.start
    if not (current or ended):
        return (2, 0, 0)
    if current:
        return (0, 0, -_ordinal(value.start))
    return (1, -_ordinal(ended), -_ordinal(value.start))


def _ordinal(date: PartialDate | None) -> int:
    return date.year * 100 + (date.month or 0) if date else 0


def check_page(view: CareerFacts) -> CheckPage:
    grouped: tuple[tuple[str, str, CareerKind, Sequence[Fact]], ...] = (
        ("jobs", "Jobs", "job", latest_first(view.jobs)),
        ("education", "Education", "education", latest_first(view.education)),
        ("skills", "Skills", "skill", view.skills),
        ("courses", "Courses and certificates", "certification", view.certifications),
        ("languages", "Languages", "language", view.languages),
        ("achievements", "Awards and achievements", "achievement", view.achievements),
        ("links", "Links", "link", view.links),
    )
    look_first: list[Item] = []
    groups: list[Group] = []
    every: list[UUID] = []
    for key, heading, kind, facts in grouped:
        items: list[Item] = []
        for fact in facts:
            every.append(fact.id)
            doubtful = fact.confirmed_at is None and bool(fact.doubts)
            (look_first if doubtful else items).append(item_of(fact))
        groups.append(Group(key, heading, kind, tuple(items)))
    return CheckPage(
        look_first=tuple(look_first),
        groups=tuple(groups),
        waiting=view.waiting_count,
        certain=len(view.certain_ids),
        certain_digest=digest_of(view.certain_ids),
        seen=digest_of(every),
        state=view.resume.state if view.resume else NO_RESUME,
        unkept=unkept_sentence(view.unkept),
        unused=view.unused,
        unused_words=unused_sentence(sum(len(part.lines) for part in view.unused)),
        from_pictures=FROM_PICTURES if view.from_pictures and view.waiting_count else None,
    )


class NotACareerFactError(Exception):
    def __init__(self) -> None:
        super().__init__("the fact is not of work or study")


def item_of(fact: Fact) -> Item:
    value = fact.value
    if not isinstance(
        value, Job | Education | Skill | Certification | Language | Achievement | Link
    ):
        raise NotACareerFactError
    confirmed = fact.confirmed_at is not None
    doubts = () if confirmed else tuple(DOUBT_SENTENCES[doubt] for doubt in fact.doubts)
    return replace(
        _shown(fact.id, value, confirmed),
        evidence=fact.evidence,
        doubts=doubts,
        incomplete=UNREADABLE_WORD in value.model_dump_json(),
        stated_at=fact.created_at if fact.source == "user" else None,
    )


def _shown(fact_id: UUID, value: CareerValue, confirmed: bool) -> Item:
    match value:
        case Job():
            title = value.title or value.employer or ""
            employer = value.employer if value.title else None
            return Item(
                id=fact_id,
                kind="Job",
                title=title,
                name=f"{title} at {employer}" if employer else title,
                confirmed=confirmed,
                card=True,
                lines=_present(
                    employer,
                    value.location,
                    period_words(value.start, value.end, value.current),
                ),
                points=value.highlights,
            )
        case Education():
            studied = ", ".join(_present(value.degree, value.field))
            institution = value.institution if studied else None
            title = studied or value.institution or ""
            return Item(
                id=fact_id,
                kind="Education",
                title=title,
                name=f"{title} at {institution}" if institution else title,
                confirmed=confirmed,
                card=True,
                lines=_present(
                    institution,
                    period_words(value.start, value.end, current=False),
                    value.result and f"Result: {value.result}",
                ),
            )
        case Skill():
            return Item(id=fact_id, kind="Skill", title=value.name, confirmed=confirmed)
        case Certification() | Language() | Achievement():
            return Item(id=fact_id, title=value.name, confirmed=confirmed)
        case Link():
            return Item(
                id=fact_id,
                lines=_present(LINK_KIND_WORDS[value.link_kind]),
                title=value.url,
                address=value.url,
                confirmed=confirmed,
            )
        case _:
            assert_never(value)


def _present(*texts: str | None) -> tuple[str, ...]:
    return tuple(text for text in texts if text)
