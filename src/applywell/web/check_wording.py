import calendar
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, assert_never

from applywell.schemas.career import CareerKind, DegreeLevel
from applywell.schemas.check_page import Said
from applywell.schemas.page_copy import UNREADABLE_WORD
from applywell.schemas.resume_facts import Doubt, FactPart, LinkKind, PartialDate
from applywell.services.career_dates import month_and_year

CONFIRMED = "Confirmed"
REMOVED = "Removed"
CORRECTED = "Saved and confirmed"
ADDED = "Added and confirmed"
ALREADY_ON_THE_LIST = "Already on the list:"
WAITS_ON_THE_LIST = "This is already on the list, waiting for you to confirm it."
ALL_ON_THE_LIST = "All of these are already on the list."
SEE_THE_ONE = "See the one you already have"
SEE_ONE_OF_THEM = "See one of them on the list"
CORRECT_REASON = (
    "What you save is confirmed. "
    "If your resume is read the same way again, the old wording is not listed again."
)
ADD_REASON = "What you add here is confirmed, and used to find jobs and apply for them."
CHECK_WHAT_WAS_READ = "Check what was read"
YOUR_FACTS = "Experience, education and skills"
ADD_YOUR_FACTS = "Add your jobs, education and skills by hand"
ALREADY_HAS = "Your profile already has this."
GONE_WHILE_CORRECTING = (
    "This was removed or changed after you opened this page, so nothing was saved. "
    "What you typed is still below, for you to copy."
)
NOTHING_TO_CONFIRM_AT_ONCE = "There was nothing left to confirm at once."
CHANGED_SO_NOTHING = "What was read has changed, so nothing was confirmed."
CHANGED = "What was read from your resume has changed."
GONE = "That is no longer there."
MAY_BE_OFFERED_AGAIN = "A later reading of your resume can offer it again."
NO_LONGER_THERE = "The one you removed is no longer in your profile."
UNREADABLE = (
    f"A word here could not be read and stands as {UNREADABLE_WORD}. "
    "Choose “Correct” and type the word."
)
TYPE_THE_WORD = f"Type the word that stands as {UNREADABLE_WORD}, or take it out."
FROM_PICTURES = (
    "Your resume was copied from pictures of its pages, so a letter or a number can be wrong. "
    "Compare names, numbers and dates with your resume before you confirm them."
)
REPEATED = (
    "Your profile already has this, so it was not confirmed. If it is there twice, remove one."
)
ALSO_CHANGED = "The list has also changed since it was shown to you. This is how it is now."
HOW_IT_IS_NOW = "This is how the list is now."
BEING_READ = "Your resume is being read. This list may change when that is done."


def said_sentence(said: Said, *, confirmed: int = 0, doubtful: int = 0) -> str:
    """What stands alone. A fact that can be named is said with its name instead."""
    match said:
        case Said.CONFIRMED:
            sentence = f"{CONFIRMED}."
        case Said.CONFIRMED_AT_ONCE:
            done = f"{confirmed} confirmed." if confirmed else "The clear ones are confirmed."
            sentence = f"{done} {_need_a_look(doubtful)}" if doubtful else done
        case Said.NOTHING_AT_ONCE:
            sentence = NOTHING_TO_CONFIRM_AT_ONCE
        case Said.CHANGED_SO_NOTHING:
            sentence = CHANGED_SO_NOTHING
        case Said.GONE:
            sentence = GONE
        case Said.REMOVED:
            sentence = f"{NO_LONGER_THERE} {MAY_BE_OFFERED_AGAIN}"
        case Said.REPEATED:
            sentence = REPEATED
        case Said.UNREADABLE:
            sentence = UNREADABLE
        case Said.CORRECTED:
            sentence = f"{CORRECTED}."
        case Said.ADDED:
            sentence = f"{ADDED}."
        case _:
            assert_never(said)
    return sentence


def added_sentence(kind: CareerKind, count: int) -> str:
    return f"{ADDED} {count} {KIND_NOUNS[kind][1]}."


def full_sentence(kind: CareerKind, at_most: int, held: int) -> str:
    many = KIND_NOUNS[kind][1]
    holds = f"Your profile holds {at_most} {many} at most"
    room = at_most - held
    if room > 0:
        return f"{holds}, so there is room for only {room} more."
    if room < 0:
        # A reading is not limited, so more than one may have to go before there is room.
        return f"{holds} and now has {held}. Remove {1 - room} before you add another."
    return f"{holds}, and it is full. Remove one you no longer need before you add another."


@dataclass(frozen=True)
class PageWords:
    title: str
    reason: str


def check_page_words(waiting: int) -> PageWords:
    """The page is for checking only while something waits for it."""
    if waiting:
        return PageWords(
            CHECK_WHAT_WAS_READ, "Only what you confirm is used to find jobs and apply for them."
        )
    return PageWords(YOUR_FACTS, "What is confirmed here is used to find jobs and apply for them.")


def waiting_sentence(waiting: int) -> str:
    return "1 thing waits for you" if waiting == 1 else f"{waiting} things wait for you"


def summary_heading(waiting: int) -> str:
    return waiting_sentence(waiting) if waiting else "Everything here is confirmed"


def confirm_all_words(certain: int, doubtful: int) -> str:
    if doubtful:
        return "Confirm the clear one" if certain == 1 else f"Confirm the {certain} clear ones"
    return "Confirm it" if certain == 1 else f"Confirm all {certain}"


def doubtful_sentence(doubtful: int, waiting: int) -> str:
    if doubtful == waiting:
        return "Look at each one below, and confirm it or remove it."
    return f"{_need_a_look(doubtful)} {'It comes' if doubtful == 1 else 'They come'} first below."


def _need_a_look(doubtful: int) -> str:
    return f"{doubtful} still {'needs' if doubtful == 1 else 'need'} a closer look."


DOUBT_SENTENCES: Final[Mapping[Doubt, str]] = {
    Doubt.SEVERAL_DATES: (
        "Your resume has several dates here. Check that these are the right ones."
    ),
    Doubt.DATE_NOT_READ: "A date here could not be read. Check the dates against your resume.",
    Doubt.DATES_FROM_EMPLOYER_LINE: (
        "The dates come from the line that names the employer, "
        "so they may belong to another job there."
    ),
    Doubt.DATES_NOT_AS_COPIED: (
        "The dates were set apart from this job. Check that they are its dates."
    ),
    Doubt.BULLETS_BELOW_ENTRY: (
        "Some points stood further down. Check that they belong to this job."
    ),
    Doubt.BULLETS_UNDER_A_HEADING: (
        "Some points were under another heading. Check that they are of this job."
    ),
    Doubt.UNSURE_BULLET_END: (
        "It is not clear where each point ends. Check that none is cut short or joined to another."
    ),
    Doubt.LINES_SHARED: (
        "The same lines of your resume were used for another entry too. "
        "Check that these details belong here."
    ),
    Doubt.ANOTHER_EMPLOYER_BETWEEN: (
        "Another employer is named in between. Check that this employer is right."
    ),
    Doubt.VALUE_ACROSS_LINES: (
        "A name here runs over more than one line. Check that it reads correctly."
    ),
    Doubt.MAY_NOT_BE_WHOLE: (
        "This may be cut short or joined to something else. Compare it with your resume."
    ),
    Doubt.MAY_BE_A_LABEL: "This may be a heading in your resume and not a skill.",
    Doubt.EMPLOYER_MAY_INCLUDE_PLACE: (
        "The name of the employer may have a place in it. Check the name."
    ),
    Doubt.LIKE_A_CONFIRMED_JOB: (
        "This looks like a job you already confirmed. "
        "If it is the same job, remove the one that is not right."
    ),
    Doubt.LIKE_A_CONFIRMED_COURSE: (
        "This looks like education you already confirmed. "
        "If it is the same course, remove the one that is not right."
    ),
    Doubt.UNREADABLE_WORD: UNREADABLE,
}

CORRECT_HEADINGS: Final[Mapping[str, str]] = {
    "job": "Correct this job",
    "education": "Correct this education",
    "skill": "Correct this skill",
    "certification": "Correct this course or certificate",
    "language": "Correct this language",
    "achievement": "Correct this award or achievement",
    "link": "Correct this link",
}


@dataclass(frozen=True)
class AddWords:
    """On the page that adds and on the button that leads to it, and to add one more."""

    heading: str
    again: str


ADD_WORDS: Final[Mapping[CareerKind, AddWords]] = {
    "job": AddWords("Add a job", "Add another job"),
    "education": AddWords("Add education", "Add more education"),
    "skill": AddWords("Add skills", "Add more skills"),
    "certification": AddWords("Add courses or certificates", "Add more courses or certificates"),
    "language": AddWords("Add languages", "Add more languages"),
    "achievement": AddWords("Add awards or achievements", "Add more awards or achievements"),
    "link": AddWords("Add a link", "Add another link"),
}
MONTH_NAMES: Final[Mapping[str, str]] = {
    str(month): calendar.month_name[month] for month in range(1, 13)
}

KIND_NOUNS: Final[Mapping[CareerKind, tuple[str, str]]] = {
    "job": ("job", "jobs"),
    "education": ("course of study", "courses of study"),
    "skill": ("skill", "skills"),
    "certification": ("course or certificate", "courses or certificates"),
    "language": ("language", "languages"),
    "achievement": ("award or achievement", "awards or achievements"),
    "link": ("link", "links"),
}

# None for what this page does not list.
UNKEPT_NOUNS: Final[Mapping[FactPart, tuple[str, str] | None]] = {
    FactPart.FULL_NAME: None,
    FactPart.EMAIL: None,
    FactPart.PHONE: None,
    FactPart.CITY: None,
    FactPart.COUNTRY: None,
    FactPart.EMPLOYER: ("employer name", "employer names"),
    FactPart.POSITION: KIND_NOUNS["job"],
    FactPart.TITLE: ("job title", "job titles"),
    FactPart.JOB_LOCATION: ("job place", "job places"),
    FactPart.DATES: ("date", "dates"),
    FactPart.HIGHLIGHT: ("point about a job", "points about jobs"),
    FactPart.EDUCATION: KIND_NOUNS["education"],
    FactPart.INSTITUTION: ("school or college name", "school or college names"),
    FactPart.DEGREE: ("degree", "degrees"),
    FactPart.FIELD: ("subject", "subjects"),
    FactPart.RESULT: ("grade", "grades"),
    FactPart.LINK: KIND_NOUNS["link"],
    FactPart.SKILL: KIND_NOUNS["skill"],
    FactPart.CERTIFICATION: KIND_NOUNS["certification"],
    FactPart.LANGUAGE: KIND_NOUNS["language"],
    FactPart.ACHIEVEMENT: KIND_NOUNS["achievement"],
}

LINK_KIND_WORDS: Final[Mapping[LinkKind, str | None]] = {
    "linkedin": "LinkedIn",
    "github": "GitHub",
    "portfolio": "Portfolio",
    "other": None,
}
DEGREE_LEVELS: Final[Mapping[DegreeLevel, str]] = {
    "high_school": "High school",
    "associate": "Associate's degree",
    "bachelor": "Bachelor's degree",
    "master": "Master's degree",
    "mba": "MBA",
    "phd": "Doctor of Philosophy (PhD)",
    "other_doctorate": "Another doctorate, such as MD or JD",
    "none_of_these": "None of these, or not finished",
}
LINK_KIND_CHOICES: Final[Mapping[str, str]] = {
    kind: words or "Other" for kind, words in LINK_KIND_WORDS.items()
}


def unkept_sentence(unkept: Mapping[FactPart, int]) -> str | None:
    counted: Counter[tuple[str, str]] = Counter()
    for part, count in unkept.items():
        noun = UNKEPT_NOUNS[part]
        if noun:
            counted[noun] += count
    said = [f"{count} {one if count == 1 else many}" for (one, many), count in counted.items()]
    if not said:
        return None
    listed = said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"
    return f"{listed} could not be read. Compare with your resume."


def unused_sentence(count: int) -> str | None:
    if not count:
        return None
    counted = "1 line of your resume is" if count == 1 else f"{count} lines of your resume are"
    return f"{counted} not used here."


def period_words(start: PartialDate | None, end: PartialDate | None, current: bool) -> str:
    until = "now" if current else end and month_and_year(end)
    if start and until:
        return f"{month_and_year(start)} to {until}"
    if start:
        return f"From {month_and_year(start)}"
    if current:
        return "Until now"
    return f"Until {until}" if until else "No dates"
