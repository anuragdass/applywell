from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from applywell.schemas.application_forms import FormModel
from applywell.schemas.jobs import ExternalId

type AnswerOrigin = Literal["profile", "account", "resume", "model"]
type NotForTheModel = Literal[
    "work_permission", "pay", "identity", "record", "agreement", "relationship", "document", "plans"
]


class TextAnswer(FormModel):
    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, repr=False)


class ChoiceAnswer(FormModel):
    kind: Literal["choices"] = "choices"
    choice_ids: tuple[ExternalId, ...] = Field(min_length=1, repr=False)


class ResumeAnswer(FormModel):
    kind: Literal["resume"] = "resume"


class HistoryAnswer(FormModel):
    """Entries of the profile, which the form asks for field by field."""

    kind: Literal["history"] = "history"
    fact_ids: tuple[UUID, ...] = Field(min_length=1)


type AnswerValue = Annotated[
    TextAnswer | ChoiceAnswer | ResumeAnswer | HistoryAnswer, Field(discriminator="kind")
]


class Answered(FormModel):
    outcome: Literal["answered"] = "answered"
    question_id: ExternalId
    value: AnswerValue
    origin: AnswerOrigin
    fact_ids: tuple[UUID, ...] = ()


class LeftEmpty(FormModel):
    """Not needed: optional, or filled in by the form itself."""

    outcome: Literal["left_empty"] = "left_empty"
    question_id: ExternalId


class ForTheModel(FormModel):
    outcome: Literal["for_the_model"] = "for_the_model"
    question_id: ExternalId


class ForThePerson(FormModel):
    outcome: Literal["for_the_person"] = "for_the_person"
    question_id: ExternalId
    topic: NotForTheModel | None = None


type QuestionOutcome = Annotated[
    Answered | LeftEmpty | ForTheModel | ForThePerson, Field(discriminator="outcome")
]


class PersonOnlyTopics(FormModel):
    """Phrases that keep a question from the model. A star stands for any ending of the word."""

    work_permission: tuple[str, ...]
    pay: tuple[str, ...]
    identity: tuple[str, ...]
    record: tuple[str, ...]
    agreement: tuple[str, ...]
    relationship: tuple[str, ...]
    document: tuple[str, ...]
    plans: tuple[str, ...]
    dealings_with_the_employer: tuple[str, ...]
    """Only together with the name of the employer who asks."""
