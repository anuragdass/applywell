"""Which questions ask for something that is true of the person whoever asks.

Only these may be answered again from what was written for another employer. A question counts when
every word of it is known, since "the product" or "a customer" is another one on every form.
"""

import re
from typing import Final

_OPENING: Final = (
    r"(?:(?:please )?(?:enter|provide|state|share|list|select|specify) (?:your )?"
    r"|(?:what is|whats|what are|which is) your |your )?"
)
_NOW: Final = r"(?:(?:current|present|most recent|latest) )?"
_SOMETHING: Final = (
    r"(?:(?!(?:the|our|ours|your|this|these|that|those|it|its|them|us|we|here|any|another|other"
    r"|account|membership|similar|such|same|above|below|or|and|if)\b)\w+)"
)
_THING: Final = rf"{_SOMETHING}(?: {_SOMETHING}){{0,4}}"
_NAMED: Final = "|".join(
    (
        r"(?:(?:preferred|legal|full|first|given|middle|last|family|chosen|maiden) )*name"
        r"(?: pronunciation)?",
        r"(?:phonetic|name) (?:spelling|pronunciation)",
        rf"{_NOW}(?:job )?(?:title|employer|occupation|profession)",
        r"(?:(?:home|current|residential|mailing) )?(?:zip|postal|post) ?code",
        r"(?:zip|postal|post) code",
        r"(?:(?:home|current) )?(?:city|town|state|province|county|region|country|location"
        r"|time ?zone)(?: of residence)?",
        r"country of residence",
        r"(?:linkedin|github|gitlab|portfolio|personal|twitter|x|stack ?overflow|kaggle|behance"
        r"|dribbble|medium|google scholar)(?: (?:website|site|profile|account|page))?"
        r"(?: (?:url|link|address))?",
        r"(?:website|portfolio|blog)(?: (?:url|link))?",
        r"(?:(?:highest|latest|most recent) )?(?:level of )?(?:education|degree|qualification)"
        r"(?: (?:level|obtained|completed|earned|achieved))?",
        r"(?:(?:university|college|school|high school|undergraduate|graduate) )?"
        r"(?:university|college|school|major|gpa|grade point average|field of study|discipline)",
        r"(?:graduation (?:year|date)|year of graduation)",
        r"(?:native|first|spoken) languages?",
        r"languages(?: spoken)?",
        r"(?:tee ?)?shirt size",
        r"dietary (?:requirements|restrictions|needs)",
    )
)
_DISABILITY: Final = r"(?:disabled|(?:a|any) (?:disability|disabilities))"
_PRIVATE: Final = "|".join(
    (
        rf"{_OPENING}(?:(?:preferred|personal|gender) )*pronouns?",
        rf"{_OPENING}(?:gender(?: identity)?|sex|sexual orientation|race|ethnicity"
        r"|race (?:and|or) ethnicity|race ethnicity|ethnic (?:background|origin)|age|birthday"
        r"|date of birth|marital status|(?:protected )?veteran status|disability(?: status)?)",
        r"are you hispanic(?: or)? latino|are you hispanic|are you transgender",
        r"are you a (?:protected |military |u ?s )*veteran",
        rf"(?:do you have|do you live with|are you) {_DISABILITY}",
        r"are you (?:at least|over) (?:16|18|21)(?: years)?(?: of age| old)?(?: or older)?",
        r"do you identify as (?:transgender|lgbtq?i?a?)",
        r"have you ever been convicted of a(?:ny)?"
        r" (?:crime|felony|misdemeanou?r|criminal offen[cs]e|felony or misdemeanou?r)",
    )
)
_PAY: Final = "|".join(
    (
        rf"{_OPENING}(?:(?:current|expected|desired|minimum|annual|base|gross) )*"
        r"(?:salary|ctc|compensation|pay|hourly rate|day rate|wage)"
        r"(?: (?:expectations?|requirements?|range))?(?: in (?:usd|inr|lpa|dollars|rupees))?",
        r"what (?:salary|pay|compensation) (?:do|would) you (?:expect|like|want)",
        r"what are your (?:salary|pay|compensation) (?:expectations|requirements)",
    )
)
_PERMISSION: Final = "|".join(
    (
        rf"{_OPENING}(?:citizenship(?: status)?|nationality|visa (?:status|type)"
        r"|(?:current )?(?:immigration|work authori[sz]ation) status)",
        r"(?:do|will) you (?:need|require|have|hold) (?:an? )?(?:valid )?"
        r"(?:work |h ?1b )?(?:visa|work permit|green card)",
    )
)
_ASKED: Final = "|".join(
    (
        rf"{_OPENING}(?:{_NAMED})",
        *(_PRIVATE, _PAY, _PERMISSION),
        r"(?:which|what) languages do you speak(?: fluently)?",
        rf"(?:do|can) you speak(?: fluent)? {_THING}(?: fluently)?",
        r"where do you(?: currently)? live",
        r"what (?:city|state|country) do you(?: currently)? live in",
        r"where are you(?: currently)? (?:based|located)",
        r"do you (?:have|hold) an?(?: (?:valid|current|full|clean))*"
        r" (?:driving|drivers?|driver s) licen[cs]e",
        rf"do you (?:have|hold) (?:an? )?{_THING}"
        r" (?:degree|diploma|licen[cs]e|certificate|certification|qualification)",
        rf"(?:how many )?(?:total )?years of(?: (?:work|professional))? experience"
        rf"(?: do you have)?(?: (?:with|in|using) {_THING})?(?: do you have)?",
        rf"how many years of {_THING} experience do you have",
        rf"do you have(?: (?:professional|hands on|work))? experience (?:with|in|using) {_THING}",
        rf"do you have(?: (?:at least|over|more than))? \d+(?: or more)? years of"
        rf"(?: (?:work|professional))? experience(?: (?:with|in|using) {_THING})?",
        r"are you(?: willing| able| open)*(?: to)? travel(?:ling)?(?: up to)?(?: \d+)?"
        r"(?: percent)?(?: of the time)?",
        r"are you (?:willing|able|open|available) to work(?: on)?"
        r" (?:nights|weekends|evenings|holidays|shifts|overtime|full time|part time)",
    )
)
_ABOUT_THE_PERSON: Final = re.compile(rf"(?:{_ASKED})")


def asks_about_the_person(asked: str) -> bool:
    """Of a question in plain words."""
    return _ABOUT_THE_PERSON.fullmatch(asked) is not None
