"""What a model says the email addresses in a job post are for."""

from typing import Annotated, Literal

from pydantic import BeforeValidator, Field

from applywell.schemas.copied_answer import Answer, Line, Text, as_list, as_object, at_most

type AddressPurpose = Literal["applying", "questions", "other"]


def _as_purpose(value: object) -> object:
    return value if value in ("applying", "questions") else "other"


class SortedAddress(Answer):
    """What one address in the job post is for."""

    address: Line = Field(description="Number of the address")
    purpose: Annotated[AddressPurpose, BeforeValidator(_as_purpose)] = Field(
        default="other",
        description="applying: applications or resumes for this job are sent there. questions: "
        "it is given for questions about this job or its hiring. other: anything else",
    )
    first_name: Text = Field(
        default="",
        description="First name of the person the post says it belongs to. Usually empty",
    )


class SortedAddresses(Answer):
    """The addresses of one job post by purpose."""

    addresses: Annotated[
        list[Annotated[SortedAddress, BeforeValidator(as_object)]],
        BeforeValidator(as_list),
        at_most(20),
    ] = Field(description="One for each address, in their order")
