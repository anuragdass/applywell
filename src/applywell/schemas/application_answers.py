from datetime import date
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field

from applywell.schemas.application_forms import FormModel
from applywell.schemas.jobs import ExternalId

type AnswerOrigin = Literal["profile", "account", "resume", "model", "person", "given_before"]
"""Of the model: only answers from before it could but suggest them."""
PERSON_TEXT_MAX_LENGTH: Final = 5000
type NotForTheModel = Literal[
    "work_permission", "pay", "identity", "record", "agreement", "relationship", "document", "plans"
]

type RestsOn = Literal[
    "home",
    "name",
    "job",
    "notice",
    "experience",
    "skill",
    "study",
    "languages",
    "language",
    "certificate",
    "link",
    "permission",
    "age",
    "situation",
    "nothing",
]
"""The part of the profile that an answer of the person goes with. The last three are in no
profile, and of these an age and a situation, such as a driving licence, change all the same."""


class TextAnswer(FormModel):
    """To a question that takes a file, it is what goes into the text field offered instead."""

    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, repr=False)


class ChoiceAnswer(FormModel):
    kind: Literal["choices"] = "choices"
    choice_ids: tuple[ExternalId, ...] = Field(min_length=1, repr=False)
    free_text: str | None = Field(default=None, min_length=1, repr=False)
    """What was written beside a choice such as "Other"."""


class AgreedAnswer(FormModel):
    """The box is ticked. One that stays unticked has no answer."""

    kind: Literal["agreed"] = "agreed"


class ResumeAnswer(FormModel):
    kind: Literal["resume"] = "resume"


class HistoryAnswer(FormModel):
    """Entries of the profile, which the form asks for field by field."""

    kind: Literal["history"] = "history"
    fact_ids: tuple[UUID, ...] = Field(min_length=1)


type AnswerValue = Annotated[
    TextAnswer | ChoiceAnswer | AgreedAnswer | ResumeAnswer | HistoryAnswer,
    Field(discriminator="kind"),
]
type PersonAnswer = Annotated[TextAnswer | ChoiceAnswer | AgreedAnswer, Field(discriminator="kind")]


class Answered(FormModel):
    outcome: Literal["answered"] = "answered"
    question_id: ExternalId
    value: AnswerValue
    origin: AnswerOrigin
    fact_ids: tuple[UUID, ...] = ()


class Suggestion(FormModel):
    """What the model would answer. It counts for nothing until the person has taken it."""

    value: PersonAnswer
    because: tuple[str, ...] = Field(min_length=1, repr=False)
    """The lines of the profile that it rests on."""
    fact_ids: tuple[UUID, ...] = ()


class LeftEmpty(FormModel):
    """Not needed: optional, or filled in by the form itself."""

    outcome: Literal["left_empty"] = "left_empty"
    question_id: ExternalId
    by_the_person: bool = False
    suggestion: Suggestion | None = None


class ForTheModel(FormModel):
    outcome: Literal["for_the_model"] = "for_the_model"
    question_id: ExternalId


class ForThePerson(FormModel):
    outcome: Literal["for_the_person"] = "for_the_person"
    question_id: ExternalId
    topic: NotForTheModel | None = None
    suggestion: Suggestion | None = None


type QuestionOutcome = Annotated[
    Answered | LeftEmpty | ForTheModel | ForThePerson, Field(discriminator="outcome")
]


class GivenText(FormModel):
    kind: Literal["text"] = "text"
    text: str = Field(min_length=1, repr=False)


class GivenChoices(FormModel):
    """By their words, since every form numbers its choices in its own way."""

    kind: Literal["choices"] = "choices"
    labels: tuple[str, ...] = Field(min_length=1, repr=False)


type GivenValue = Annotated[GivenText | GivenChoices, Field(discriminator="kind")]


class GivenAnswer(FormModel):
    """An answer of the person that also counts wherever the same is asked again."""

    question_key: str
    label: str
    value: GivenValue
    rests_on: RestsOn
    about: str | None
    """What narrows that part down, such as the one skill that was asked about."""
    facts_key: str
    """What that part said when the answer was given."""
    counts_until: date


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
    for_one_employer: tuple[str, ...]
    """What an answer of the person counts for once only."""
