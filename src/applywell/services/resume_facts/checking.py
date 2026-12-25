"""Keeps of a model's answer only what the lines it points at hold. Nothing is ever repaired."""

from collections.abc import Callable

from applywell.schemas.resume_answer import NamedList, ResumeAnswer, StatedValue
from applywell.schemas.resume_facts import (
    CheckedResume,
    DropReason,
    Fact,
    FactPart,
    LinkFact,
    Residence,
)
from applywell.services.resume_facts.contacts import (
    Candidate,
    email_key,
    find_emails,
    find_links,
    find_phones,
    link_kind,
    phone_key,
)
from applywell.services.resume_facts.dates import is_only_dates
from applywell.services.resume_facts.education import check_education
from applywell.services.resume_facts.entries import Entries
from applywell.services.resume_facts.experience import Experience
from applywell.services.resume_facts.proof import Proof, unique
from applywell.services.resume_facts.text_index import Span, comparison_key
from applywell.services.resume_facts.wording import (
    holds_a_list,
    holds_several_fields,
    names_a_school,
)
from applywell.services.resume_text.cleaning import comparable_link

# A certification's own name may hold a comma.
_LISTED_APART = frozenset({FactPart.SKILL, FactPart.LANGUAGE})


def check_answer(answer: ResumeAnswer, resume_text: str) -> CheckedResume:
    return _Checker(Proof(resume_text)).check(answer)


class _Checker:
    def __init__(self, proof: Proof) -> None:
        self.proof = proof

    def check(self, answer: ResumeAnswer) -> CheckedResume:
        text = self.proof.index.text
        full_name = self._stated(FactPart.FULL_NAME, answer.full_name)
        email = self._contact(FactPart.EMAIL, answer.email, find_emails(text), email_key)
        phone = self._contact(FactPart.PHONE, answer.phone, find_phones(text), phone_key)
        residence = self._residence(answer)
        links = self._links(answer)
        entries = Entries(self.proof, (*answer.experience, *answer.education))
        experience = Experience(self.proof, entries, answer.experience).check()
        education = check_education(self.proof, entries, answer.education)
        # An employer, title or school is not also a skill, however the model files it.
        taken = frozenset(
            comparison_key(value)
            for value in (
                *(job.employer for job in experience),
                *(position.title for job in experience for position in job.positions),
                *(study.institution for study in education),
            )
            if value
        )
        return CheckedResume(
            full_name=full_name,
            email=email,
            phone=phone,
            residence=residence,
            links=links,
            experience=experience,
            education=education,
            skills=self._names(FactPart.SKILL, answer.skills, taken),
            certifications=self._names(FactPart.CERTIFICATION, answer.certifications, taken),
            languages=self._names(FactPart.LANGUAGE, answer.languages, taken),
            instructions_found=self.proof.instructions_found,
            dropped=tuple(self.proof.dropped),
        )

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

    def _links(self, answer: ResumeAnswer) -> tuple[LinkFact, ...]:
        candidates = find_links(self.proof.index.text)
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

    def _names(
        self, part: FactPart, groups: list[NamedList], taken: frozenset[str]
    ) -> tuple[Fact, ...]:
        facts: list[Fact] = []
        for group in groups:
            lines = self.proof.lines
            spans = [span for n in group.lines if (span := lines.span(n, n))]
            if together := lines.run(group.lines):
                spans.append(together)
            for name in filter(None, group.names):
                match self._name(part, name, spans, taken):
                    case DropReason() as reason:
                        self.proof.drop(part, reason)
                    case Fact() as fact:
                        facts.append(fact)
        return unique(facts, lambda fact: comparison_key(fact.value))

    def _name(
        self, part: FactPart, name: str, spans: list[Span], taken: frozenset[str]
    ) -> Fact | DropReason:
        index = self.proof.index
        place = next((found for span in spans if (found := index.find_words(name, span))), None)
        if not place:
            return DropReason.VALUE_NOT_ON_LINES
        written = index.written(place)
        if self.proof.states_private_matter(place, written):
            return DropReason.PRIVATE_DETAIL
        if comparison_key(written) in taken:
            return DropReason.ALREADY_ANOTHER_FACT
        if holds_several_fields(written) or (part in _LISTED_APART and holds_a_list(written)):
            return DropReason.MORE_THAN_ONE_FACT
        if is_only_dates(written) or (part is FactPart.CERTIFICATION and names_a_school(written)):
            return DropReason.WRONG_KIND
        return Fact(value=written, evidence=self.proof.evidence(index.lines(place)))
