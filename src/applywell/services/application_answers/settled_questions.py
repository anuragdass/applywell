"""Which questions a line of the profile settles, so that a no can rest on it.

As with work permission, a question counts only when every word of it is known: "remote" in "Have
you led remote teams?" asks nothing about the workplaces that a person accepts.
"""

import re
from collections.abc import Mapping
from typing import Final, Literal

from applywell.schemas.application_forms import Question
from applywell.services.application_answers.wording import plain_words

type Settled = Literal["home", "workplaces", "moving", "years"]

_OPENS_MORE: Final = (
    "and|or|but|with|without|for|if|unless|while|who|whose|that|which|when|where|because|since|as"
    "|to|from|by|have|has|having|own|owning|hold|able|willing|plus|not"
)
_PLACE: Final = rf"(?:(?!(?:{_OPENS_MORE})\b)[^\W\d_]+)(?: (?!(?:{_OPENS_MORE})\b)[^\W\d_]+){{0,4}}"
_NOW: Final = r"(?: currently| presently| now| already)?"
_WISHES: Final = (
    rf"(?:are|would) you{_NOW}(?: be)? (?:open|willing|happy|comfortable|prepared|ready|ok|okay)"
)
_WORKPLACE: Final = (
    r"(?:remote|remotely|hybrid|on ?site|in person|from home|in (?:an|the|our) office|in office)"
)
_THIS_JOB: Final = r"(?: for (?:this|the) (?:job|position|role))?"
_COUNTED: Final = r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
_ALL_WORK: Final = r"(?:(?:total|overall|full time|professional|work|working) )*experience"

_ASKED: Final[Mapping[Settled, re.Pattern[str]]] = {
    "home": re.compile(
        rf"(?:do you{_NOW} (?:live|reside)|are you{_NOW} (?:living|residing|located|based))"
        rf" (?:in|near|within) {_PLACE}"
        rf"|are you{_NOW} (?:a resident of|local to) {_PLACE}"
    ),
    "workplaces": re.compile(
        rf"{_WISHES}(?: to| with)?(?: work| working)?(?: in)?(?: an?)?(?: fully)? {_WORKPLACE}"
        rf"(?: work)?(?: (?:job|position|role|setting|environment|model|schedule))?{_THIS_JOB}"
        rf"|do you accept (?:fully )?{_WORKPLACE} (?:jobs|positions|roles|work)"
    ),
    "moving": re.compile(
        rf"(?:{_WISHES} (?:to|with) (?:relocate|relocating|relocation|move|moving)"
        rf"|would you (?:consider )?(?:relocate|relocating|move|moving))"
        rf"(?: to {_PLACE})?{_THIS_JOB}"
    ),
    "years": re.compile(
        rf"do you have (?:at least |over |more than |a minimum of )?{_COUNTED}"
        rf"(?: or more| plus)? years(?: or more)?(?: of)? {_ALL_WORK}(?: in total)?"
        r"|how many years of (?:(?:total|overall|professional|work|working) )+experience"
        r" do you have(?: in total| overall)?"
        r"|how many years have you worked in (?:total|all)"
    ),
}


def asks_only_about(topic: Settled, question: Question) -> bool:
    # A description can turn the question into a narrower one.
    if plain_words(question.description):
        return False
    return _ASKED[topic].fullmatch(plain_words(question.label)) is not None
