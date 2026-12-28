"""Keeps of a model's answer only what the lines it points at hold. Nothing is ever repaired."""

from collections.abc import Callable

from applywell.schemas.resume_answer import (
    Education,
    ItemKind,
    Position,
    ResumeAnswer,
    ResumeItems,
    StatedValue,
)
from applywell.schemas.resume_facts import (
    CheckedResume,
    DoubtedFact,
    DropReason,
    Fact,
    FactPart,
    LinkFact,
    Residence,
)
from applywell.services.comparable_text import comparison_key
from applywell.services.quoting.text_index import Span
from applywell.services.resume_facts.achievements import Achievements
from applywell.services.resume_facts.contacts import (
    Candidate,
    email_key,
    find_emails,
    find_links,
    find_phones,
    is_bare,
    link_kind,
    phone_key,
)
from applywell.services.resume_facts.education import check_education
from applywell.services.resume_facts.entries import Entries
from applywell.services.resume_facts.experience import Experience
from applywell.services.resume_facts.headings import Section
from applywell.services.resume_facts.names import NameChecker, ProvenItems
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.skill_lines import SkillLineFinder
from applywell.services.resume_facts.unused_lines import find_unused_lines
from applywell.services.resume_text.cleaning import comparable_link


def check_answer(
    answer: ResumeAnswer, resume_text: str, items: ResumeItems | None = None
) -> CheckedResume:
    return ResumeCheck(answer, resume_text).finish(items)


class ResumeCheck:
    """The checks of the first answer, which say what lines a second one is asked about."""

    def __init__(self, answer: ResumeAnswer, resume_text: str) -> None:
        self.proof = proof = Proof(resume_text)
        text = proof.index.text
        emails, phones, urls = find_emails(text), find_phones(text), find_links(text)
        self.full_name = self._stated(FactPart.FULL_NAME, answer.full_name)
        self.email = self._contact(FactPart.EMAIL, answer.email, emails, email_key)
        self.phone = self._contact(FactPart.PHONE, answer.phone, phones, phone_key)
        self.residence = self._residence(answer)
        self.links = self._links(answer, urls)
        entries = Entries(proof, (*answer.experience, *answer.education))
        work = Experience(proof, entries, answer.experience)
        self.experience = work.check()
        work.count_unattached_bullets()
        self.education = check_education(proof, entries, answer.education)
        self.names = NameChecker(proof, self._taken())
        self.certifications = self.names.check(FactPart.CERTIFICATION, answer.certifications)
        self.languages = self.names.check(FactPart.LANGUAGE, answer.languages)
        self.claimed_achievements = answer.achievements
        # Headed lists that no model pointed at must not make an empty answer look usable.
        answered = any(
            (
                self.full_name,
                self.email,
                self.phone,
                self.residence,
                self.links,
                self.experience,
                self.education,
                *(group.first_line for group in answer.skills),
                *answer.achievements,
                *(group.names for group in (*answer.certifications, *answer.languages)),
            )
        )
        self.finder = SkillLineFinder(proof)
        self.lines = self.finder.find(
            answer.skills,
            entries=self._entry_lines(answer),
            contacts=self._contact_parts(answer, (*emails, *phones), urls),
            with_headed=answered,
        )

    @property
    def skill_lines(self) -> str:
        """What the second answer is to take apart, or nothing."""
        return self.finder.text_of(self.lines)

    def finish(self, items: ResumeItems | None) -> CheckedResume:
        """`items` is None if there were no lines to ask about, or no usable answer."""
        proven = ProvenItems()
        if items is not None:
            sent = self.finder.sent(self.lines)
            proven = self.names.prove(
                items.items,
                sent,
                withheld=self.finder.withheld(self.lines),
                headings=self.lines.headings,
                labels=self.finder.row_labels(self.lines, sent),
            )
        certifications = self._merged(self.certifications, proven, FactPart.CERTIFICATION)
        languages = self._merged(self.languages, proven, FactPart.LANGUAGE)
        self._count_unread(proven, items)
        headed = {
            section
            for number, section in enumerate(self.proof.sections, 1)
            if number not in self.lines.subheadings
        }
        for section, part, kept in (
            (Section.CERTIFICATIONS, FactPart.CERTIFICATION, certifications),
            (Section.LANGUAGES, FactPart.LANGUAGE, languages),
        ):
            if section in headed and not kept:
                self.proof.drop(part, DropReason.LIST_NOT_READ)
        achievements = self._achievements(certifications)
        checked = CheckedResume(
            full_name=self.full_name,
            email=self.email,
            phone=self.phone,
            residence=self.residence,
            links=self.links,
            experience=self.experience,
            education=self.education,
            skills=proven.skills,
            certifications=certifications,
            languages=languages,
            achievements=achievements,
            instructions_found=self.proof.instructions_found,
            dropped=tuple(self.proof.dropped),
        )
        unused = find_unused_lines(self.proof, checked, self.lines.subheadings)
        return checked.model_copy(update={"unused_lines": unused})

    def _achievements(self, certifications: tuple[Fact, ...]) -> tuple[DoubtedFact, ...]:
        points = (
            highlight
            for job in self.experience
            for position in job.positions
            for highlight in position.highlights
        )
        lines = [
            Span(fact.evidence.start, fact.evidence.end, line_hyphens_kept=True)
            for fact in (*points, *certifications)
        ]
        names = [fact.value for fact in certifications]
        return Achievements(self.proof, lines, names).check(self.claimed_achievements)

    def _merged(
        self, first: tuple[Fact, ...], proven: ProvenItems, part: FactPart
    ) -> tuple[Fact, ...]:
        """The second answer wins over the first for what it saw."""
        kind: ItemKind = "spoken_language" if part is FactPart.LANGUAGE else "certification"
        kept = (
            fact for fact in first if kind in proven.kinds.get(comparison_key(fact.value), {kind})
        )
        return unique((*kept, *proven.facts.get(part, ())), lambda fact: comparison_key(fact.value))

    def _taken(self) -> frozenset[str]:
        """What a job, a course or a home already states is not also a skill."""
        positions = tuple(position for job in self.experience for position in job.positions)
        stated = (
            *(job.employer for job in self.experience),
            *(position.title for position in positions),
            *(position.location for position in positions),
            *(highlight.value for position in positions for highlight in position.highlights),
            *(study.institution for study in self.education),
            *((self.residence.city, self.residence.country) if self.residence else ()),
        )
        return frozenset(comparison_key(value) for value in stated if value)

    def _entry_lines(self, answer: ResumeAnswer) -> set[int]:
        """The lines that the answer gives to a job or a course."""
        claims: tuple[Position | Education, ...] = (*answer.experience, *answer.education)
        last = len(self.proof.lines.spans)
        lines = {job.employer_line for job in answer.experience}
        for claim in claims:
            lines.update(range(max(claim.first_line, 1), min(claim.last_line, last) + 1))
        return lines

    def _contact_parts(
        self, answer: ResumeAnswer, reached: tuple[Candidate, ...], urls: tuple[Candidate, ...]
    ) -> list[Span]:
        """The ways to reach the person, and their name, wherever they are written."""
        own = {comparable_link(link.url) for link in self.links}
        # "node.js" reads as a web address too: a bare name is one only if it is the person's.
        parts = [
            found.span
            for found in (
                *reached,
                *(url for url in urls if url.key in own or not is_bare(url.written)),
            )
        ]
        name = answer.full_name
        span = self.proof.lines.span(name.line, name.line) if name else None
        if name and span and (place := self.proof.index.find_words(name.value, span)):
            parts.append(place)
        return parts

    def _count_unread(self, proven: ProvenItems, items: ResumeItems | None) -> None:
        """What a list may hold and no skill stands for. No skills are never left unsaid."""
        unread = self.lines.claimed
        if items is not None:
            unread += self.finder.unread(self.lines, proven.places)
        refused = sum(
            drop.part is FactPart.SKILL and drop.reason is DropReason.PRIVATE_DETAIL
            for drop in self.proof.dropped
        )
        for _ in range(self.lines.private - refused):
            self.proof.drop(FactPart.SKILL, DropReason.PRIVATE_DETAIL)
        counted = any(drop.part is FactPart.SKILL for drop in self.proof.dropped)
        if not unread and self.lines.expected and not proven.skills and not counted:
            unread = 1
        for _ in range(unread):
            self.proof.drop(FactPart.SKILL, DropReason.LIST_NOT_READ)

    def _stated(self, part: FactPart, claim: StatedValue | None) -> Fact | None:
        if claim is None or not claim.value or not (span := self.proof.line(part, claim.line)):
            return None
        value = self.proof.value(part, claim.value, span)
        return None if value is None else Fact(value=value, evidence=self.proof.evidence(span))

    def _written_contact(
        self,
        part: FactPart,
        value: str,
        number: int,
        candidates: tuple[Candidate, ...],
        key: Callable[[str], str],
    ) -> tuple[str, Span] | None:
        """A contact that code itself reads on that line and the model agrees with."""
        if not (span := self.proof.line(part, number)):
            return None
        wanted = key(value)
        for candidate in candidates:
            if (
                candidate.key == wanted
                and span.contains(candidate.span)
                and not self.proof.index.is_excluded(candidate.span)
            ):
                return candidate.written, span
        self.proof.drop(part, DropReason.VALUE_NOT_ON_LINES)
        return None

    def _contact(
        self,
        part: FactPart,
        claim: StatedValue | None,
        candidates: tuple[Candidate, ...],
        key: Callable[[str], str],
    ) -> Fact | None:
        if claim is None or not claim.value:
            return None
        found = self._written_contact(part, claim.value, claim.line, candidates, key)
        return (
            None if found is None else Fact(value=found[0], evidence=self.proof.evidence(found[1]))
        )

    def _residence(self, answer: ResumeAnswer) -> Residence | None:
        claim = answer.residence
        if claim is None or not (claim.city or claim.country):
            return None
        if not (span := self.proof.line(FactPart.CITY, claim.line)):
            return None
        city = self.proof.value(FactPart.CITY, claim.city, span)
        country = self.proof.value(FactPart.COUNTRY, claim.country, span)
        if not (city or country):
            return None
        return Residence(city=city, country=country, evidence=self.proof.evidence(span))

    def _links(
        self, answer: ResumeAnswer, candidates: tuple[Candidate, ...]
    ) -> tuple[LinkFact, ...]:
        links: list[LinkFact] = []
        for claim in answer.links:
            if not claim.url:
                continue
            found = self._written_contact(
                FactPart.LINK, claim.url, claim.line, candidates, comparable_link
            )
            if found:
                url, span = found
                kind = link_kind(url, claim.kind)
                links.append(LinkFact(kind=kind, url=url, evidence=self.proof.evidence(span)))
        return unique(links, lambda link: comparable_link(link.url))
