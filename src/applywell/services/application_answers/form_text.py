"""The questions of a form as the model reads them."""

from collections.abc import Iterator, Sequence
from typing import Final

from applywell.schemas.application_forms import Question

# A list of countries or states costs more than all the rest, and its names can be matched.
MOST_CHOICES_SHOWN: Final = 40
CHOOSING: Final = ("single_choice", "multiple_choice", "yes_no")


def lists_its_choices(question: Question) -> bool:
    return question.kind in CHOOSING and len(question.choices) <= MOST_CHOICES_SHOWN


def written_question(number: int, question: Question) -> str:
    return "\n".join(_lines(number, question))


def batches(
    questions: Sequence[Question], *, max_bytes: int, max_questions: int
) -> Iterator[tuple[Question, ...]]:
    batch: list[Question] = []
    size = 0
    for question in questions:
        length = len(written_question(max_questions, question).encode())
        if batch and (size + length > max_bytes or len(batch) == max_questions):
            yield tuple(batch)
            batch, size = [], 0
        batch.append(question)
        size += length
    if batch:
        yield tuple(batch)


def _lines(number: int, question: Question) -> Iterator[str]:
    yield f"Question {number}: {' '.join(f'{question.label} {question.description}'.split())}"
    if not lists_its_choices(question):
        yield f"({_how_to_write(question)})"
        return
    yield "(several may be taken)" if question.kind == "multiple_choice" else "(take one)"
    for position, choice in enumerate(question.choices, 1):
        yield f"  {position}) {' '.join(choice.label.split())}"


def _how_to_write(question: Question) -> str:
    if question.kind in CHOOSING:
        return "answer in text with one name, which is looked up in a long list"
    if question.kind == "long_text":
        return "answer in text, at most three sentences"
    return "answer in text, a few words"
