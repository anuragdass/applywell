"""Which questions ask for something that is true of the person whoever asks.

Only these may be answered again from what was written for another employer. A question counts when
every word of it is known, since "the product" or "related experience" is another one on every form.
So experience counts only with a skill that is known by name.
"""

import re
import tomllib
from functools import cache
from importlib.resources import files
from typing import Final

import pycountry
from pydantic import BaseModel, ConfigDict

from applywell.services.application_answers.wording import plain_words
from applywell.services.skill_search import skill_spellings

_OPENING: Final = (
    r"(?:(?:please )?(?:enter|provide|state|share|list|select|specify) (?:your )?"
    r"|(?:what is|whats|what are|which is) your |your )?"
)
_NOW: Final = r"(?:(?:current|present|most recent|latest) )?"
_NAMED: Final = "|".join(
    (
        r"(?:(?:preferred|legal|full|first|given|middle|last|family|chosen|maiden) )*name"
        r"(?: pronunciation)?",
        r"(?:phonetic|name) (?:spelling|pronunciation)",
        rf"{_NOW}(?:employer|occupation|profession)",
        r"(?:current|present|most recent|latest) (?:(?:job )?title|company|role|position)",
        r"(?:(?:home|current|residential|mailing) )?(?:zip|postal|post) ?code",
        r"(?:zip|postal|post) code",
        r"(?:(?:home|current) )?(?:city|town|state|province|county|region|country"
        r"|time ?zone)(?: of residence)?",
        r"(?:home|current) location",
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
        r"(?:are you )?hispanic(?:(?: or)? latino)?|are you transgender",
        r"are you a (?:protected |military |u ?s )*veteran",
        rf"(?:do you have|do you live with|are you) {_DISABILITY}",
        r"are you (?:(?:at least|over) )?(?:16|18|21)(?: years)?(?: of age| old)?"
        r"(?: or (?:older|over))?",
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
_DEGREE: Final = (
    r"(?:(?:bachelor|master|associate|doctoral|doctorate|phd|mba|jd|juris doctor(?: jd)?|law"
    r"|nursing|college|university|high school)s?(?: s)?)"
)
_CREDENTIAL: Final = r"(?:pmp|cpa|cfa|cissp|cpr|cdl|rn|osha|scrum master|teaching|nursing|forklift)"
# In plain words C, C++ and C# are one, so an answer about one would count for the others.
_SYMBOL: Final = re.compile(r"[+#]|^.$")
# As people call them, where the ISO name is another one.
_MORE_LANGUAGES: Final = frozenset(
    ("cantonese", "farsi", "greek", "khmer", "mandarin", "odia", "punjabi")
)


class _KnownSkills(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    names: tuple[str, ...]


class _Language(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    name: str
    alpha_2: str | None = None


def asks_about_the_person(asked: str) -> bool:
    """Of a question in plain words."""
    return _about_the_person().fullmatch(asked) is not None


@cache
def _about_the_person() -> re.Pattern[str]:
    skill = f"(?:{_any_of(_skills())})"
    skills = rf"{skill}(?: (?:and|or) {skill})?"
    language = f"(?:{_any_of(_languages())})"
    asked = (
        rf"{_OPENING}(?:{_NAMED})",
        *(_PRIVATE, _PAY, _PERMISSION),
        rf"{_OPENING}(?:current )?notice period(?: in (?:days|weeks|months))?",
        r"(?:which|what) languages do you speak(?: fluently)?",
        rf"(?:do|can) you speak(?: fluent)? {language}(?: fluently)?",
        rf"are you (?:fluent|proficient) in (?:{language}|{skills})",
        r"(?:which|what) languages are you (?:fluent|proficient) in",
        r"where do you(?: currently)? live",
        r"(?:can you|are you able to) work(?: fully)? (?:remotely|from home)",
        r"(?:which|what) (?:city|state|country) do you(?: currently)? (?:live|reside) in",
        r"where are you(?: currently)? (?:based|located)",
        r"do you (?:have|hold) an?(?: (?:valid|current|full|clean))*"
        r" (?:driving|drivers?|driver s) licen[cs]e",
        rf"do you (?:have|hold) (?:an? )?{_DEGREE} (?:degree|diploma)",
        rf"do you (?:have|hold) (?:an? )?(?:valid |current )?(?:{_CREDENTIAL}|{skill})"
        r" (?:licen[cs]e|certificate|certification)",
        r"(?:how many )?(?:total )?years of(?: (?:work|professional))? experience(?: do you have)?",
        r"(?:how many )?years of(?: (?:work|professional))? experience"
        rf"(?: do you have)? (?:with|in|using) {skills}(?: do you have)?",
        rf"how many years of {skills} experience do you have",
        rf"do you have(?: (?:professional|hands on|work))? experience (?:with|in|using) {skills}",
        r"do you have(?: (?:at least|over|more than))? \d+(?: or more)? years of"
        rf"(?: (?:work|professional))? experience(?: (?:with|in|using) {skills})?",
        r"are you(?: willing| able| open)*(?: to)? travel(?:ling)?(?: up to)?(?: \d+)?"
        r"(?: percent)?(?: of the time)?",
        r"are you (?:willing|able|open|available) to work(?: on)?"
        r" (?:nights|weekends|evenings|holidays|shifts|overtime|full time|part time)",
    )
    return re.compile(f"(?:{'|'.join(asked)})")


def _any_of(names: frozenset[str]) -> str:
    return "|".join(map(re.escape, sorted(names, key=len, reverse=True)))


def _skills() -> frozenset[str]:
    listed = skill_spellings()
    spellings = (*listed.known, *(name for group in listed.group for name in group.spellings))
    file = files(__package__).joinpath("known_skills.toml")
    more = _KnownSkills.model_validate(tomllib.loads(file.read_text(encoding="utf-8"))).names
    known = (*spellings, *more)
    return frozenset(plain_words(name) for name in known if _SYMBOL.search(name) is None)


def _languages() -> frozenset[str]:
    every = map(_Language.model_validate, pycountry.languages)
    return _MORE_LANGUAGES.union(plain_words(one.name) for one in every if one.alpha_2)
