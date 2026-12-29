"""Whether an answer names a day or a state that passes, after which it is not true any more."""

import calendar
import re
from typing import Final

_MONTHS: Final = "|".join(
    name for name in (*calendar.month_name, *calendar.month_abbr, "sept") if name not in ("", "May")
)
_WEEKDAYS: Final = "|".join(calendar.day_name)
_LENGTH: Final = r"(?:day|week|month|year)s?"
_COUNT: Final = (
    r"(?:\d+|an?|the|about|around|few|couple|of|several|one|two|three|four"
    r"|five|six|seven|eight|nine|ten|twelve)"
)
_ORDINAL: Final = r"\d{1,2}(?:st|nd|rd|th)"
# "May" is far more often no month.
_IN_MAY: Final = (
    r"(?:in|by|mid|early|late|from|until|till|of|this|next|on|available|free|\d|\d(?:st|nd|rd|th))"
    r"[ -]may\b|\bmay \d|^\W*may\W*$"
)
_LASTS: Final = re.compile(
    r"\b(?:(?:after|once|when|from|upon) (?:(?:the|an|your|my) )?"
    r"(?:(?:job )?offer|acceptance|hired?|selection|selected|joining)"
    r"|(?:when|once|if|as) (?:needed|required|necessary|requested|asked)"
    r"|since (?:\w+ )?(?:19|20)\d\d|once an?|available now|after hours|24/7)\b",
    re.IGNORECASE,
)
_STATE_THAT_PASSES: Final = re.compile(
    r"\b(?:next|soon|shortly|until|till|tomorrow|today|tonight|upcoming|coming|pending|ongoing|yet"
    r"|expir\w+|renew\w*|ends|ending|end of|relocating|leaving|awaiting|scheduled|booked|enrolled"
    r"|(?:from|right|for|not|as of) now|about to|going to|(?:in|under) (?:progress|process|review)"
    r"|starting(?! (?:salary|pay))|starts?(?: \w+)? (?:on|in|from)"
    r"|moving (?:to|from|out|in|back)"
    r"|(?:waiting|applied|registered|preparing|studying|training) for|working towards?"
    r"|serving (?:\w+ )*notice|on (?:\w+ )?(?:notice|leave|bench|probation)"
    r"|last (?:working )?day|lwd"
    rf"|this (?:day|week|month|quarter|year|semester|summer|winter|spring|autumn|fall|{_WEEKDAYS})"
    rf"|in (?:{_COUNT} )+{_LENGTH}|{_LENGTH} (?:left|remaining|ago|to go)"
    rf"|(?:from|by|before|after|on|as of) (?:the )?(?:{_ORDINAL}\b|\d{{1,2}}/\d"
    rf"|(?:\d{{1,2}}\.? )?(?:{_MONTHS}|{_WEEKDAYS})\b))\b",
    re.IGNORECASE,
)
_DAY: Final = re.compile(
    r"\b(?:19|20)\d\d\b|\b\d{1,2}/\d|\b\d{1,2}-\d{1,2}-\d|\b\d{1,2}\.\d{1,2}\."
    rf"|\b\d{{1,2}}\.(?!5\b)\d{{1,2}}\b(?!\+? ?(?:{_LENGTH}|yrs?)\b)"
    rf"|\b(?:{_ORDINAL}|{_MONTHS}|{_WEEKDAYS}|after|once|when|mid"
    r"|(?:month|year) end|weekend|summer|winter|autumn|christmas|new year|diwali|easter|holidays"
    rf"|(?:by|since|before) (?:the )?\d+|from (?:the )?\d+(?! ?(?:to|-|{_LENGTH})))\b"
    rf"|\b{_IN_MAY}",
    re.IGNORECASE,
)


def names_a_passing_state(text: str) -> bool:
    return _STATE_THAT_PASSES.search(_LASTS.sub(" ", text)) is not None


def names_a_day(text: str) -> bool:
    return _DAY.search(_LASTS.sub(" ", text)) is not None
