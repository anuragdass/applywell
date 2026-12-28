"""The questions of a Lever job, read from the page where people apply: no feed publishes them."""

import hashlib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Final

from pydantic import ValidationError
from selectolax.lexbor import LexborHTMLParser, LexborNode

from applywell.clients.form_parts import FormParts, choice_kind, usable_id
from applywell.clients.html_text import html_to_text
from applywell.clients.job_feed import FeedResponseInvalidError, rejection_reason
from applywell.schemas.application_forms import (
    AnswerField,
    AnswerKind,
    ApplicationForm,
    Choice,
    Question,
    SectionKind,
)

_FORM: Final = "form#application-form"
_PART_OF_THE_PAGE: Final = ".section"
_QUESTIONS: Final = ".application-question, .section:has(> .application-additional)"
# The page shows these once a place is chosen, and never needs them.
_NOT_SHOWN_YET: Final = ".hidden .application-question"
_CHOOSES_A_SURVEY: Final = "select.candidate-location"
_CONTROLS: Final = "input:not([type=hidden]), select, textarea"
_BOXES: Final = ("radio", "checkbox")
_LABELS: Final = (
    ".application-label .text",
    ".application-label",
    "h4",
    ".application-answer-alternative",
)
_HINTS: Final = (".description", "textarea[placeholder]")
_REQUIRED_MARK: Final = ".required"
_KINDS: Final[Mapping[str, AnswerKind]] = {
    "text": "short_text",
    "email": "short_text",
    "tel": "short_text",
    "url": "short_text",
    "textarea": "long_text",
    "select": "single_choice",
    "radio": "single_choice",
    "checkbox": "multiple_choice",
    "file": "file",
}
_KINDS_OF_SECTIONS: Final[Mapping[SectionKind, AnswerKind]] = {
    "location": "location",
    "consent": "consent",
}
_SECTIONS: Final[Mapping[str, SectionKind]] = {
    "location": "location",
    "eeo": "compliance",
    "surveysResponses": "demographic",
    "pronouns": "demographic",
    "consent": "consent",
}


class _UnknownShapeError(ValueError):
    pass


@dataclass(frozen=True)
class _Asked:
    """A question as it stands on the page."""

    node: LexborNode
    controls: tuple[LexborNode, ...]

    @cached_property
    def names(self) -> tuple[str, ...]:
        named = (control.attributes.get("name") for control in self.controls)
        return tuple(dict.fromkeys(filter(None, named)))

    @property
    def name(self) -> str:
        return self.names[0] if self.names else ""

    @property
    def section(self) -> SectionKind:
        return _SECTIONS.get(self.name.partition("[")[0], "application")

    @property
    def label(self) -> str:
        return _first_text(self.node, _LABELS)

    @property
    def hint(self) -> str:
        found = self.node.css_first(", ".join(_HINTS))
        return "" if found is None else found.attributes.get("placeholder") or _text(found)

    @property
    def required(self) -> bool:
        return self.node.css_first(f"{_REQUIRED_MARK}, [required]") is not None


def parse_application_form(body: bytes, *, site: str, job_id: str) -> ApplicationForm:
    form = LexborHTMLParser(body).css_first(_FORM)
    if form is None:
        raise FeedResponseInvalidError("the response is not a Lever application page")
    parts = FormParts()
    known = {node.mem_id for node in form.css(_CHOOSES_A_SURVEY)}
    not_shown = {node.mem_id for node in form.css(_NOT_SHOWN_YET)}
    for node in form.css(_QUESTIONS):
        asked = _Asked(node, tuple(one for one in node.css(_CONTROLS) if one.mem_id not in known))
        known.update(control.mem_id for control in asked.controls)
        if asked.controls and node.mem_id in not_shown:
            _report(parts, asked, "only asked once a place is chosen on the page", required=False)
        elif asked.controls:
            _add(parts, asked)
    for control in form.css(_CONTROLS):
        if control.mem_id not in known:
            asked = _Asked(control, (control,))
            _report(parts, asked, "a field outside the known questions", required=None)
    for part in form.css(_PART_OF_THE_PAGE):
        _add_notice(parts, part)
    return parts.as_form("lever", site, job_id)


def _add(parts: FormParts, asked: _Asked) -> None:
    try:
        parts.add(_question(asked))
    except _UnknownShapeError as error:
        _report(parts, asked, str(error), required=asked.required)
    except ValidationError as error:
        reason = rejection_reason(error, subject="question")
        _report(parts, asked, reason, required=asked.required)


def _report(parts: FormParts, asked: _Asked, reason: str, *, required: bool | None) -> None:
    parts.report(
        asked.section,
        reason,
        field_id=usable_id(asked.name),
        label=asked.label or None,
        required=required,
    )


def _question(asked: _Asked) -> Question:
    if len(asked.names) != 1:
        raise _UnknownShapeError("the fields of the question do not belong together")
    return Question(
        **dict(_answer_field(asked)),
        label=asked.label,
        description=asked.hint,
        required=asked.required,
        section=asked.section,
    )


def _answer_field(asked: _Asked) -> AnswerField:
    raw_type = _type(asked.controls[0])
    kind = _KINDS_OF_SECTIONS.get(asked.section) or _KINDS.get(raw_type)
    if kind is None:
        return AnswerField(id=asked.name, kind="unsupported", raw_type=raw_type)
    if kind not in ("single_choice", "multiple_choice"):
        return AnswerField(id=asked.name, kind=kind)
    choices = tuple(_choices(asked))
    return AnswerField(id=asked.name, kind=choice_kind(kind, choices), choices=choices)


def _choices(asked: _Asked) -> Iterator[Choice]:
    first, *_ = asked.controls
    if first.tag == "select":
        for option in first.css("option"):
            if option.attributes.get("value"):
                yield _choice(_text(option))
        return
    for box in asked.controls:
        if _type(box) in _BOXES:
            # The words beside the box go into a field of their own.
            yield _choice(_words_beside(box), takes_free_text="name" not in box.attributes)


def _choice(label: str, *, takes_free_text: bool = False) -> Choice:
    # What the page calls a choice can be a whole sentence, longer than an id may be.
    digest = hashlib.sha256(label.encode()).hexdigest()[:16]
    return Choice(id=digest, label=label, takes_free_text=takes_free_text)


def _words_beside(box: LexborNode) -> str:
    label = box.parent
    while label is not None and label.tag != "label":
        label = label.parent
    if label is None:
        raise _UnknownShapeError("a choice without words")
    return _text(label)


def _type(control: LexborNode) -> str:
    if control.tag != "input":
        return control.tag or ""
    return (control.attributes.get("type") or "text").lower()


def _first_text(node: LexborNode, selectors: tuple[str, ...]) -> str:
    found = (node.css_first(selector) for selector in selectors)
    return next((_text(one) for one in found if one is not None), "")


def _text(node: LexborNode) -> str:
    words = html_to_text(node.html or "")
    mark = node.css_first(_REQUIRED_MARK)
    return words if mark is None else words.removesuffix(html_to_text(mark.html or "")).strip()


def _add_notice(parts: FormParts, part: LexborNode) -> None:
    heading = part.css_first("h4")
    if heading is None:
        return
    paragraphs = [_text(child) for child in part.iter() if child.tag == "p"]
    if text := "\n\n".join(filter(None, paragraphs)):
        parts.add_notice("application", _text(heading), text)
