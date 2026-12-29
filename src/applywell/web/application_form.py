"""The fields for questions of an application form, and what the person entered in them."""

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Final

from starlette.datastructures import FormData

from applywell.schemas.application_answers import (
    PERSON_TEXT_MAX_LENGTH,
    AgreedAnswer,
    Answered,
    ChoiceAnswer,
    ForThePerson,
    LeftEmpty,
    PersonAnswer,
    Suggestion,
    TextAnswer,
)
from applywell.schemas.application_forms import Choice, Question
from applywell.services.application_answers import asks_for_the_resume
from applywell.services.application_answers.wording import is_a_number
from applywell.services.applications import SettledView
from applywell.web.hidden_characters import clean_text

LEAVE_EMPTY: Final = "leave-empty"
ONLY: Final = "only"
"""The field that names the one question a form asks, where the application has more."""
PROFILE_VERSION: Final = "profile_version"
SUGGESTED: Final = "suggested"
"""The field with the versions of the suggestions that a form showed."""
AGREED: Final = "yes"
MOST_CHOICES_IN_VIEW: Final = 8
NOT_ANSWERED: Final = "This question needs an answer."
NOT_A_NUMBER: Final = "Enter a number in digits, such as 3 or 2.5."
NOT_A_DATE: Final = "Enter a date that exists, as year-month-day, such as 2027-03-31."
LOOKED_AT_AGAIN: Final = (
    "Your profile has changed, so this answer is looked at again. Enter it here, or cancel to take "
    "it from your profile."
)
NOT_OFFERED: Final = "Choose one of the answers in the list."
SHORT_TEXT_MAX_LENGTH: Final = 1000
WITHOUT_WORDS: Final = "A question with no text on the employer's page"
_CHOOSING: Final = ("single_choice", "multiple_choice", "yes_no")
_WRITING: Final = ("short_text", "long_text", "number", "date", "location")
_LINE_END: Final = re.compile(r"\r\n|\r|\n")


@dataclass(frozen=True)
class QuestionField:
    question: Question
    counts_elsewhere: bool
    text: str = field(default="", repr=False)
    chosen: tuple[str, ...] = field(default=(), repr=False)
    beside: str = field(default="", repr=False)
    for_all_jobs: bool = True
    errors: tuple[str, ...] = ()
    beside_errors: tuple[str, ...] = ()
    because: tuple[str, ...] = field(default=(), repr=False)
    """The lines of the profile that a suggested answer rests on."""
    suggested: str = field(default="", repr=False)
    """What the AI suggests now, whatever is entered."""
    suggestion_is_new: bool = False
    """Whether the person entered something else before they could see it."""
    is_looked_at_again: bool = False
    """Whether it was answered from the profile, which says something else by now."""

    @property
    def name(self) -> str:
        return field_name(self.question)

    @property
    def label(self) -> str:
        return question_words(self.question)

    @property
    def is_optional(self) -> bool:
        return not (self.question.required or self.is_looked_at_again)

    @property
    def hint(self) -> str | None:
        told = LOOKED_AT_AGAIN if self.is_looked_at_again else ""
        return " ".join(filter(None, (told, clean_text(self.question.description)))) or None

    @property
    def way(self) -> str:
        kind = self.question.kind
        if kind == "consent":
            return "tick"
        if kind == "multiple_choice":
            return "several"
        if kind in _CHOOSING:
            in_view = 1 < len(self.question.choices) <= MOST_CHOICES_IN_VIEW
            return "one" if in_view else "list"
        if kind in ("number", "date"):
            return kind
        return "line" if kind in ("short_text", "location") else "text"

    @property
    def options(self) -> dict[str, str]:
        offered = {one.id: clean_text(one.label) or one.id for one in self.question.choices}
        if self.way == "one" and not self.question.required:
            offered[LEAVE_EMPTY] = "Leave this empty"
        return offered

    @property
    def suggestion_version(self) -> str:
        """Empty while the AI suggests nothing."""
        said = f"{self.question.id}\n{self.suggested}"
        return hashlib.sha256(said.encode()).hexdigest()[:16] if self.suggested else ""

    @property
    def entered_words(self) -> str:
        labels = [self.options[one] for one in self.chosen if one in self.options]
        return ", ".join(filter(None, (self.text, *labels, self.beside)))

    @property
    def beside_label(self) -> str | None:
        """What to write next to a choice such as "Other"."""
        named = [f"“{clean_text(one.label)}”" for one in _with_words(self.question)]
        return f"If you chose {' or '.join(named)}, write it here" if named else None

    @property
    def named_errors(self) -> dict[str, tuple[str, ...]]:
        """What is wrong, by the name of the field where it is put right."""
        errors = {self.name: self.errors, f"{self.name}-beside": self.beside_errors}
        return {name: found for name, found in errors.items() if found}


@dataclass(frozen=True)
class Submitted:
    fields: tuple[QuestionField, ...] = field(repr=False)
    answers: Mapping[str, PersonAnswer | None] = field(repr=False)
    for_all_jobs: frozenset[str]
    profile_version: str
    """Of the profile as it was when the page with the questions was opened."""

    @property
    def errors(self) -> dict[str, tuple[str, ...]]:
        return errors_of(self.fields)


def errors_of(fields: Sequence[QuestionField]) -> dict[str, tuple[str, ...]]:
    return {name: found for one in fields for name, found in one.named_errors.items()}


def question_words(question: Question) -> str:
    return clean_text(question.label) or WITHOUT_WORDS


def can_be_entered(question: Question) -> bool:
    if question.kind == "file":
        return not asks_for_the_resume(question) and any(
            other.kind == "long_text" for other in question.alternatives
        )
    return question.kind in (*_CHOOSING, *_WRITING, "consent")


def field_name(question: Question) -> str:
    """Ids of a form can hold any characters, and a field's name is also its place in the page."""
    return f"question-{hashlib.sha256(question.id.encode()).hexdigest()[:16]}"


def filled_field(view: SettledView) -> QuestionField:
    """With the answer it has, or the one that is suggested."""
    filled = _filled_in(view, suggestion_of(view))
    return replace(filled, suggested=filled.entered_words) if filled.because else filled


def _filled_in(view: SettledView, suggestion: Suggestion | None) -> QuestionField:
    entered = QuestionField(
        view.question,
        view.counts_elsewhere,
        because=tuple(map(clean_text, suggestion.because)) if suggestion else (),
        is_looked_at_again=_is_looked_at_again(view),
    )
    answer = view.outcome.value if isinstance(view.outcome, Answered) and view.is_backed else None
    match suggestion.value if suggestion else answer:
        case None if entered.is_looked_at_again:
            return entered
        case None:
            return replace(entered, chosen=() if view.question.required else (LEAVE_EMPTY,))
        case TextAnswer(text=text):
            return replace(entered, text=text)
        case ChoiceAnswer(choice_ids=chosen, free_text=beside):
            return replace(entered, chosen=chosen, beside=beside or "")
        case AgreedAnswer():
            return replace(entered, chosen=(AGREED,))
        case _:
            return entered


def _is_looked_at_again(view: SettledView) -> bool:
    return isinstance(view.outcome, Answered) and not view.is_backed


def suggestion_of(view: SettledView) -> Suggestion | None:
    """None too while a suggestion rests on what the profile no longer says."""
    if not view.is_backed:
        return None
    match view.outcome:
        case ForThePerson(suggestion=suggestion) | LeftEmpty(suggestion=suggestion):
            return suggestion
        case _:
            return None


def read_submitted(views: Sequence[SettledView], form: FormData, *, all_at_once: bool) -> Submitted:
    """With all at once, what is not filled in yet stays open. A single question needs an answer
    unless it is optional, and is then left empty."""
    fields: list[QuestionField] = []
    answers: dict[str, PersonAnswer | None] = {}
    for view in views:
        entered = _entered(view, form)
        answer = _answer(entered)
        checked = replace(
            entered,
            errors=_problems(entered, answer, may_stay_open=all_at_once),
            beside_errors=_problems_beside(entered),
        )
        fields.append(checked)
        stays_open = all_at_once and answer is None and LEAVE_EMPTY not in entered.chosen
        if not checked.named_errors and not stays_open:
            answers[view.question.id] = answer
    kept = frozenset(one.question.id for one in fields if one.for_all_jobs)
    return Submitted(tuple(fields), answers, kept, _typed(form, PROFILE_VERSION))


def _entered(view: SettledView, form: FormData) -> QuestionField:
    name = field_name(view.question)
    values = [value for value in form.getlist(name) if isinstance(value, str)]
    chooses = view.question.kind in (*_CHOOSING, "consent")
    entered = QuestionField(
        view.question,
        view.counts_elsewhere,
        text="" if chooses else _clean("\n".join(values)),
        chosen=tuple(dict.fromkeys(filter(None, values))) if chooses else (),
        beside=clean_text(_typed(form, f"{name}-beside")),
        for_all_jobs=view.counts_elsewhere and bool(form.getlist(f"{name}-everywhere")),
        is_looked_at_again=_is_looked_at_again(view),
    )
    suggested = filled_field(view)
    if _says_the_same(entered, suggested):
        return replace(entered, because=suggested.because, suggested=suggested.suggested)
    version = suggested.suggestion_version
    is_new = bool(version) and version not in form.getlist(SUGGESTED)
    return replace(entered, suggested=suggested.suggested, suggestion_is_new=is_new)


def _says_the_same(entered: QuestionField, suggested: QuestionField) -> bool:
    return (entered.text, set(entered.chosen), entered.beside) == (
        _clean(suggested.text),
        set(suggested.chosen),
        clean_text(suggested.beside),
    )


def _typed(form: FormData, name: str) -> str:
    value = form.get(name)
    return value if isinstance(value, str) else ""


def _clean(text: str) -> str:
    return "\n".join(clean_text(line) for line in _LINE_END.split(text)).strip()


def _answer(entered: QuestionField) -> PersonAnswer | None:
    match entered.way:
        case "tick":
            return AgreedAnswer() if entered.chosen else None
        case "one" | "list" | "several":
            chosen = tuple(one for one in entered.chosen if one != LEAVE_EMPTY)
            if not chosen:
                return None
            return ChoiceAnswer(choice_ids=chosen, free_text=entered.beside or None)
        case _:
            return TextAnswer(text=entered.text) if entered.text else None


def _problems(
    entered: QuestionField, answer: PersonAnswer | None, *, may_stay_open: bool
) -> tuple[str, ...]:
    if entered.beside and not _chose_words(entered):
        named = " or ".join(f"“{clean_text(one.label)}”" for one in _with_words(entered.question))
        return (f"You wrote something beside {named}. Choose it too, or clear what you wrote.",)
    match answer:
        case None if entered.is_looked_at_again and LEAVE_EMPTY not in entered.chosen:
            return (NOT_ANSWERED,)
        case None:
            needed = entered.question.required and not may_stay_open
            return (NOT_ANSWERED,) if needed else ()
        case ChoiceAnswer(choice_ids=chosen):
            return _problems_of_choices(entered, chosen)
        case TextAnswer(text=text):
            return _problems_of_text(entered.way, text)
        case AgreedAnswer():
            return ()


def _problems_of_text(way: str, text: str) -> tuple[str, ...]:
    if way == "number" and not is_a_number(text):
        return (NOT_A_NUMBER,)
    if way == "date" and not _is_a_date(text):
        return (NOT_A_DATE,)
    return _too_long(text, PERSON_TEXT_MAX_LENGTH if way == "text" else SHORT_TEXT_MAX_LENGTH)


def _is_a_date(text: str) -> bool:
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def _problems_of_choices(entered: QuestionField, chosen: Sequence[str]) -> tuple[str, ...]:
    offered = {one.id for one in entered.question.choices}
    if not offered.issuperset(chosen) or (len(chosen) > 1 and entered.way != "several"):
        return (NOT_OFFERED,)
    return ()


def _problems_beside(entered: QuestionField) -> tuple[str, ...]:
    chosen = [one for one in _with_words(entered.question) if one.id in entered.chosen]
    if not chosen:
        return ()
    if not entered.beside:
        return (f"Write what you mean by “{clean_text(chosen[0].label)}”.",)
    return _too_long(entered.beside, SHORT_TEXT_MAX_LENGTH)


def _chose_words(entered: QuestionField) -> bool:
    return any(one.id in entered.chosen for one in _with_words(entered.question))


def _with_words(question: Question) -> list[Choice]:
    return [one for one in question.choices if one.takes_free_text]


def _too_long(text: str, limit: int) -> tuple[str, ...]:
    if len(text) <= limit:
        return ()
    over = len(text) - limit
    count = "1 character" if over == 1 else f"{over:,} characters"
    return (f"This is {count} too long. Shorten it to {limit:,} characters.",)
