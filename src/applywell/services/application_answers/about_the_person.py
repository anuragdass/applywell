"""Which questions ask for something that is true of the person whoever asks, and which part of the
profile the answer goes with.

Only these may be answered again from what was written for another employer. A question counts when
every word of it is known, since "the product" or "related experience" is another one on every form.
So experience counts only with a skill that is known by name. What somebody would do for a job, such
as travel, work at weekends or work from home, depends on the job.
"""

import re
from collections.abc import Collection, Mapping
from functools import cache
from typing import Final

from applywell.schemas.application_answers import RestsOn
from applywell.services.application_answers.names_asked_about import (
    CREDENTIALS,
    known_languages,
    known_skills,
)

_OPENING: Final = (
    r"(?:(?:please )?(?:enter|provide|state|share|list|select|specify) (?:your )?"
    r"|(?:what is|whats|what are|which is) your |your )?"
)
_NOW: Final = r"(?:(?:current|present|most recent|latest) )?"
_HOME: Final = "|".join(
    (
        rf"{_OPENING}(?:(?:home|current|residential|mailing) )?(?:zip|postal|post) ?code",
        rf"{_OPENING}(?:current )?(?:city|town|state|province|county|country|time ?zone)"
        r"(?: of residence)?",
        rf"{_OPENING}current location",
        r"where do you(?: currently)? live|where are you(?: currently)? (?:based|located)",
        r"(?:which|what) (?:city|state|country) do you(?: currently)? (?:live|reside) in",
    )
)
_NAME: Final = "|".join(
    (
        rf"{_OPENING}(?:(?:preferred|legal|full|first|given|middle|last|family|chosen|maiden) )*"
        r"name(?: pronunciation)?",
        rf"{_OPENING}(?:phonetic|name) (?:spelling|pronunciation)",
    )
)
_JOB: Final = "|".join(
    (
        rf"{_OPENING}{_NOW}(?:employer|occupation|profession)",
        rf"{_OPENING}(?:current|present|most recent|latest)"
        r" (?:(?:job )?title|company|role|position)",
        rf"{_OPENING}(?:(?:current|expected|desired|minimum|annual|base|gross) )*"
        r"(?:salary|ctc|compensation|pay|hourly rate|day rate|wage)"
        r"(?: (?:expectations?|requirements?|range))?(?: in (?:usd|inr|lpa|dollars|rupees))?",
        r"what (?:salary|pay|compensation) (?:do|would) you (?:expect|like|want)",
        r"what are your (?:salary|pay|compensation) (?:expectations|requirements)",
    )
)
_NOTICE: Final = rf"{_OPENING}(?:current )?notice period(?: in (?:days|weeks|months))?"
_LINK: Final = (
    rf"{_OPENING}(?:(?:linkedin|github|gitlab|portfolio|personal|twitter|x|stack ?overflow|kaggle"
    r"|behance|dribbble|medium|google scholar)(?: (?:website|site|profile|account|page))?"
    r"(?: (?:url|link|address))?|(?:website|portfolio|blog)(?: (?:url|link))?)"
)
_DEGREE: Final = (
    r"(?:(?:bachelor|master|associate|doctoral|doctorate|phd|mba|jd|juris doctor(?: jd)?|law"
    r"|nursing|college|university|high school)s?(?: s)?)"
)
_STUDY: Final = "|".join(
    (
        rf"{_OPENING}(?:(?:highest|latest|most recent) )?(?:level of )?"
        r"(?:education|degree|qualification)(?: (?:level|obtained|completed|earned|achieved))?",
        rf"{_OPENING}(?:(?:university|college|school|high school|undergraduate|graduate) )?"
        r"(?:university|college|school|major|gpa|grade point average|field of study|discipline)",
        rf"{_OPENING}(?:graduation (?:year|date)|year of graduation)",
        rf"do you (?:have|hold) (?:an? )?{_DEGREE} (?:degree|diploma)",
    )
)
_DISABILITY: Final = r"(?:disabled|(?:a|any) (?:disability|disabilities))"
_NOTHING_IN_IT: Final = "|".join(
    (
        rf"{_OPENING}(?:tee ?)?shirt size",
        rf"{_OPENING}dietary (?:requirements|restrictions|needs)",
        rf"{_OPENING}(?:(?:preferred|personal|gender) )*pronouns?",
        rf"{_OPENING}(?:gender(?: identity)?|sex|sexual orientation|race|ethnicity"
        r"|race (?:and|or) ethnicity|race ethnicity|ethnic (?:background|origin)|birthday"
        r"|date of birth|(?:protected )?veteran status)",
        r"(?:are you )?hispanic(?:(?: or)? latino)?|are you transgender",
        r"are you a (?:protected |military |u ?s )*veteran",
        r"do you identify as (?:transgender|lgbtq?i?a?)",
    )
)
_AGE: Final = (
    r"are you (?:(?:at least|over) )?(?:16|18|21)(?: years)?(?: of age| old)?"
    r"(?: or (?:older|over))?"
)
_SITUATION: Final = "|".join(
    (
        r"do you (?:have|hold) an?(?: (?:valid|current|full|clean))*"
        r" (?:driving|drivers?|driver s) licen[cs]e",
        rf"{_OPENING}(?:marital status|disability(?: status)?)",
        rf"(?:do you have|do you live with|are you) {_DISABILITY}",
        r"have you ever been convicted of a(?:ny)?"
        r" (?:crime|felony|misdemeanou?r|criminal offen[cs]e|felony or misdemeanou?r)",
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


def rests_on(asked: str) -> RestsOn | None:
    """What a question in plain words is about. None when it is not about the person alone."""
    found = (part for part, questions in _about_the_person().items() if questions.fullmatch(asked))
    return next(found, None)


@cache
def _about_the_person() -> Mapping[RestsOn, re.Pattern[str]]:
    skill = f"(?:{_any_of(known_skills())})"
    skills = rf"{skill}(?: (?:and|or) {skill})?"
    credential = _any_of(CREDENTIALS)
    language = f"(?:{_any_of(known_languages())})"
    parts: Mapping[RestsOn, str] = {
        "home": _HOME,
        "name": _NAME,
        "job": _JOB,
        "notice": _NOTICE,
        "study": _STUDY,
        "link": _LINK,
        "permission": _PERMISSION,
        "age": _AGE,
        "situation": _SITUATION,
        "nothing": _NOTHING_IN_IT,
        "languages": "|".join(
            (
                rf"{_OPENING}(?:(?:native|first|spoken) languages?|languages(?: spoken)?)",
                r"(?:which|what) languages do you speak(?: fluently)?",
                r"(?:which|what) languages are you (?:fluent|proficient) in",
            )
        ),
        "language": "|".join(
            (
                rf"(?:do|can) you speak(?: fluent)? {language}(?: fluently)?",
                rf"are you (?:fluent|proficient) in {language}",
            )
        ),
        "certificate": (
            rf"do you (?:have|hold) (?:an? )?(?:valid |current )?(?:{credential}|{skill})"
            r" (?:licen[cs]e|certificate|certification)"
        ),
        "experience": "|".join(
            (
                r"(?:how many )?(?:total )?years of(?: (?:work|professional))? experience"
                r"(?: do you have)?",
                r"do you have(?: (?:at least|over|more than))? \d+(?: or more)? years of"
                r"(?: (?:work|professional))? experience",
            )
        ),
        "skill": "|".join(
            (
                rf"are you (?:fluent|proficient) in {skills}",
                r"(?:how many )?years of(?: (?:work|professional))? experience"
                rf"(?: do you have)? (?:with|in|using) {skills}(?: do you have)?",
                rf"how many years of {skills} experience do you have",
                rf"do you have(?: (?:professional|hands on|work))? experience (?:with|in|using)"
                rf" {skills}",
                r"do you have(?: (?:at least|over|more than))? \d+(?: or more)? years of"
                rf"(?: (?:work|professional))? experience (?:with|in|using) {skills}",
            )
        ),
    }
    return {part: re.compile(f"(?:{questions})") for part, questions in parts.items()}


def _any_of(names: Collection[str]) -> str:
    return "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
