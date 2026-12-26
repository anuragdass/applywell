"""What a length of time is: proven to be something else, the person's experience, or in doubt."""

import re

from applywell.services.experience_demand import ASKED
from applywell.services.experience_figures import SINGULAR_UNITS, Figure, is_singular
from applywell.services.experience_text import Sentence

_SOME = r"(?:(?:over|more than|nearly|almost|around|about|some|many|several) )*"

_PHRASE_END = r"\s*(?:$|[.,;!?)]|now\b|and counting\b)"

_WE_HAVE = r"\bwe(?:'ve| have)"

_ANYONE = r"(?:who|you|people|someone|candidates?|applicants?|roles?)"

type _Proof = tuple[re.Pattern[str] | None, re.Pattern[str] | None]


def _proofs(*pairs: tuple[str | None, str | None]) -> tuple[_Proof, ...]:
    return tuple(
        (re.compile(before) if before else None, re.compile(after) if after else None)
        for before, after in pairs
    )


_STATES_A_RULE = re.compile(r"\b(?:minimum|must|require[sd]?|requirement|rule|in mind|at least)\b")

_COMPANY_PROOFS = _proofs(
    (rf"{_WE_HAVE}\b(?:(?!\b{_ANYONE}\b)[^.;,]){{0,60}}?\bfor {_SOME}$", _PHRASE_END),
    (rf"{_WE_HAVE}(?: got| had| spent)? {_SOME}$", rf"{_PHRASE_END}|\s*(?:of|in|behind)\b"),
    (rf"\bour {_SOME}$", r"\s*of\b"),
    (rf"\bfor {_SOME}$", r"\s*,?\s*(?:we|our)\b"),
)

_PROOFS = _proofs(
    (None, r"\s*ago\b"),
    (None, r"[\s-]*(?:old|of age)\b(?!-)"),
    (
        r"(?<!the )(?<!for )(?<!of )\baged?(?: limit| group)?\s*"
        r"(?:[:-]|\b(?:of|between|is|below|under|above)\b)?\s*$",
        r"(?!\+?\s*(?:of\s+)?(?:experience|exp)\b)",
    ),
)

_AN_ARTICLE = re.compile(r"\b(?:a|an|the|this|our)\s+$")

_A_THING_THAT_LASTS = re.compile(
    r"[\s-]*(?:(?:full[ -]time|fixed[ -]term|paid|accredited|university|college)\s+)?"
    r"(?:degree|diploma|contract|visa|course|programme?|apprenticeship|warranty|plan|term|lease|"
    r"qualification|internship|probation|secondment|notice|sabbatical|leave|"
    r"university|college|institution)\b"
    r"(?=\s*(?:$|[.,;:()!?-]|(?:with|in|at|from|that|which|to|of|for|and|or|is|are|"
    r"role|position|programme?|scheme|course)\b))"
    r"(?![^.;,\d]{0,40}?\bexperience\b)"
)

_COMPANY = re.compile(r"\b(?:we|we've|we're|us|our|company|firm|founders)\b")

_OTHER_PEOPLE = re.compile(
    r"\b(?:join(?:ing)?|work(?:ing)? (?:with|alongside)|learn(?:ing)? from|surrounded by|led by|"
    r"mentored by)\b(?:(?!\bas\b)[^.;]){0,50}?\bwith\s+(?:(?:over|more than)\s+)?$"
)

_NAMED_HAS = re.compile(
    r"\s*(?:[-*]\s*)?(?!.*\b(?:you|candidates?|applicants?|he|she|who|someone|person|must|ideal|"
    r"successful|role|position|job)\b)[a-z][\w&.'-]*(?: [\w&.'-]+){0,3}? (?:has|boasts) "
    r"(?:(?:over|more than|nearly|almost) )?$"
)

_LINKED_AFTER = re.compile(
    r"\s*(?:(?:or more|and above|and over|plus|\+)\s*)?(?:of\s*)?"
    r"(?P<between>(?:\(?[\w/&+#'.-]+\)?(?:,\s*|\s+)){0,10}?)"
    r"(?P<word>experience|exp|expertise)\b"
)

_NOT_BETWEEN = re.compile(r"\b(?:you|we|our|will|then|before|old|age|ago)\b")

_ANOTHER_LENGTH = re.compile(r"\b(?:years?|yrs?|months?)\b")

_OFFERS_A_CHOICE = re.compile(r"\bor\b|/ ")

_NOT_WORK_AFTER_ONE = re.compile(
    r"\b(?:degree|diploma|college|university|school|programme?|course|apprenticeship|contract|"
    r"warranty|visa|lease|cycles?)\b"
)

_LINKED_BEFORE = re.compile(
    r"\b(?:experience|exp|track record)\b\.?(?:\s*\([^()\n]{0,30}\))?"
    r"(?:\s+(?:level|range|required|needed|criteria))?"
    r"(?:[^.;:,\n]{0,40}?\b(?:at least|minimum|min))?\s*(?:[:-]|\bis\b|,(?=\s*typically\b))?\s*"
    r"(?:(?:\(|~|of|a|approximately|typically|minimum|min\.?|at least|over|more than|between|"
    r"around|up ?to)\s*)*$"
)

_HEADS_THE_YEARS = re.compile(r"\bexperience(?: required)?\s*:?[ \t]*\n\s*(?:[-*\u2022]\s*)?$")

_HEADING_REACH = 40

_A_DURATION = re.compile(
    r"\b(?:for|in|after|within|every|first|next|past|last)\s+(?:(?:the|your|a|another)\s+)?"
    r"(?:(?:a minimum of|at least|over|about|around|more than)\s+)?$"
)

_AFTER_THE_FIGURE = r"\s*(?:(?:\+|plus|or more)\s*)?"

_ACTIVITY_PREPOSITION = r"(?:of|in|as(?! of)|with|at|on(?! it\b)|across|behind|within)"

_AN_ACTIVITY = re.compile(
    rf"{_AFTER_THE_FIGURE}(?:(?:{_ACTIVITY_PREPOSITION}|without (?:one|an? degree))\b|"
    r"(?!(?:counting|following|starting|during|according|including|holding|studying|attending|"
    r"pursuing|completing|training|living|residing|waiting)\b)[a-z]{2,}ing\b|"
    r"\((?:required|preferred)\)|(?:(?:is|are) )?(?:preferred|desirable|a plus)\b)"
)

_NOT_AT_WORK = re.compile(
    rf"{_AFTER_THE_FIGURE}{_ACTIVITY_PREPOSITION}\s+(?:[\w'-]+\s+){{0,3}}?"
    r"(?:coursework|training|study|studies|schooling|education|college|university|school|"
    r"student|licen[cs]e|(?<!track )record|age(?!-)|accidents?|violations?)\b"
)

_ENDS_THE_TITLE = re.compile(r"\s*(?:(?:\+|plus|or more)\s*)?(?:$|[,;()\]|/:-])")

_OPENS_AN_ASIDE = re.compile(r"\w\s*\(\s*$")

_NOT_WORK_AFTER = re.compile(
    r"\+?(?:\s+(?!(?:with|and|or|plus|in|as)\b)[\w'-]+){0,3}?\s+(?:history|checks?|degree|diploma|study|"
    r"studies|schooling|education|warranty|contract|visa|lease|residency|address|licen[cs]e|"
    r"anniversary|institution|"
    r"probation|notice|bond|term|service|award|remaining|left)\b"
    r"|\s+(?:running|in a row)\b(?!\s+[a-z])"
    r"|\+?\s+of\s+(?:college|university|high school)\b"
)

_NOT_WORK_BEFORE = re.compile(
    r"\b(?:cycles?|terms?|periods?|durations?|horizons?|contract|bond|notice|probation|warranty|"
    r"sabbatical(?: leave)?|celebrating|(?<!the )(?<!for )(?<!of )(?:ages?|aged)|vest(?:s|ing)?)"
    r"(?: of| for| is| over| after)?\s*[:(-]?\s*"
    r"(?:(?:over|after)\s+)?$"
)

_ATTRIBUTIVE = re.compile(r"-\s*(?:year|month)\b")

_LEAD_IN = re.compile(
    r"\s*(?:[-*]\s*)?(?:with|building (?:on|upon)|built on|harnessing|drawing (?:on|upon)|"
    r"backed by|thanks to|"
    r"leveraging|combining|boasting)\b"
)

_ADDRESSES_THE_PERSON = re.compile(
    r"\b(?:you|your|candidates?|applicants?|must|required|minimum|at least)\b"
)

_RARELY_ASKED = 16


def is_proven_something_else(
    low: str, sentence: Sentence, mention: re.Match[str], figure: Figure | None
) -> bool:
    start = figure.start if figure else mention.start()
    end = figure.end if figure else mention.end()
    before = low[sentence.start : start]
    after = low[end : sentence.end]
    ruled = _STATES_A_RULE.search(low, sentence.start, sentence.end)
    proofs = _PROOFS if ruled else _COMPANY_PROOFS + _PROOFS
    if any(
        (lead is None or lead.search(before)) and (tail is None or tail.match(after))
        for lead, tail in proofs
    ):
        return True
    attributive = figure and is_singular(mention) and _AN_ARTICLE.search(before)
    return bool(attributive and _A_THING_THAT_LASTS.match(after))


def is_someone_elses(before: str, after: str) -> bool:
    """Whether the sentence gives the years to the company or to the people already there."""
    if _OTHER_PEOPLE.search(before):
        return True
    if _LEAD_IN.match(before) and "," in after and not _ADDRESSES_THE_PERSON.search(before + after):
        return True
    if _NAMED_HAS.match(before):
        return True
    voices = tuple(_COMPANY.finditer(before))
    return bool(voices) and not ASKED.search(before, voices[-1].start())


def experience_named(
    low: str, sentence: Sentence, mention: re.Match[str], figure: Figure
) -> tuple[bool, re.Match[str] | None]:
    """Whether the post calls these years experience, and the words after them that do."""
    linked = _LINKED_AFTER.match(low, figure.end, sentence.end)
    if linked:
        between = linked["between"]
        borrowed = _ANOTHER_LENGTH.search(between) and not _OFFERS_A_CHOICE.search(between)
        if (
            borrowed
            or _NOT_BETWEEN.search(between)
            or (is_singular(mention) and _NOT_WORK_AFTER_ONE.search(between))
        ):
            linked = None
    named = (
        figure.labelled
        or linked is not None
        or mention["unit"] == "yoe"
        or bool(
            _LINKED_BEFORE.search(low, sentence.start, figure.start)
            and not (
                is_singular(mention) and _NOT_WORK_AFTER_ONE.search(low, figure.end, sentence.end)
            )
        )
        or (
            figure.end == sentence.end
            and bool(
                _HEADS_THE_YEARS.search(low, max(figure.start - _HEADING_REACH, 0), figure.start)
            )
        )
    )
    return named, linked


def could_ask_for_years(low: str, sentence: Sentence, figure: Figure, *, of_them: bool) -> bool:
    """Whether an unread figure may still be a demand, rather than proven schooling or history.

    "For 7 years" is a demand only where the post is plainly speaking of the person it seeks.
    """
    if (
        _NOT_WORK_AFTER.match(low, figure.end, sentence.end)
        or _NOT_WORK_BEFORE.search(low, sentence.start, figure.start)
        or _ATTRIBUTIVE.search(low, figure.start, figure.end)
    ):
        return False
    spoken_to = of_them or _ADDRESSES_THE_PERSON.search(low, sentence.start, sentence.end)
    return bool(spoken_to) or not _A_DURATION.search(low, sentence.start, figure.start)


def times_something_else(low: str, sentence: Sentence, figure: Figure) -> bool:
    """Whether a bare figure stands in brackets after something that it gives the length of."""
    aside = _OPENS_AN_ASIDE.search(low, sentence.start, figure.start)
    written = low[figure.start : figure.end]
    return bool(aside) and "+" not in written and "or more" not in written


def is_plain_when_bare(
    low: str, sentence: Sentence, figure: Figure, unit: str, *, in_title: bool
) -> bool:
    """Whether figures that nothing calls experience are still plainly years of doing something."""
    if figure.minimum >= _RARELY_ASKED:
        return False
    before = (sentence.start, figure.start)
    if unit in SINGULAR_UNITS and figure.maximum is None and _AN_ARTICLE.search(low, *before):
        return False
    after = (figure.end, sentence.end)
    return bool(
        (_AN_ACTIVITY.match(low, *after) or (in_title and _ENDS_THE_TITLE.match(low, *after)))
        and not _A_DURATION.search(low, *before)
        and not _NOT_WORK_BEFORE.search(low, *before)
        and not _NOT_WORK_AFTER.match(low, *after)
        and not _NOT_AT_WORK.match(low, *after)
    )
