"""The words the readers of a post share, each written once."""

NUMBER_WORDS = (
    *("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
    *("eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen"),
    *("eighteen", "nineteen", "twenty"),
)

QUALIFICATION = r"(?:bachelor'?s?|master'?s?|phd|doctorate|mba|msc|bsc)"

DEGREE_NAME = rf"(?:degree|diploma|ged|associate'?s|{QUALIFICATION})"

LEVEL_NAME = (
    r"(?:i{1,3}|iv|(?:level|band|grade) \d|l\d|junior|jr|mid(?:[ -]level)?|senior|sr|staff|"
    r"principal|lead|sde[ -]?\d)"
)

WISH_WORDS = (
    r"preferred|preferably|preferable|desirable|desired|ideally|optional|advantageous|beneficial"
)

PART_WORDS = r"(?:including|of which)"

OR_ANOTHER = r"(?<![\w-])or(?![\w-])(?!\s+(?:more|above|higher|equivalent|less|older|over))"

# What a posting wishes for. Wider than `WISH_WORDS`: it only ever makes a claim weaker.
WISHED = (
    rf"\bnice:|\b(?:{WISH_WORDS}|recommended|valued|appreciated|welcomed?|helpful|asset|pluses|"
    r"(?:a|an)(?: [\w-]+)? (?:plus(?! \d)|bonus|advantage)|plus points?|bonus|"
    r"brownie points|extra credit|preference|we prefer|if possible|(?:nice|good)[ -]to[ -]have|"
    r"(?:is|are|be) (?:great|nice|good|lovely|"
    r"handy|ideal)|(?:we'd|we would|would) love|set you apart)\b"
)

# What may mean that a thing is not needed after all.
DOUBTED = (
    r"n't\b|'ll (?:train|teach|learn)\b|(?<!with )\bno\b(?! (?:more|less|later|longer) )|"
    r"\b(?:not|never|neither|nor|without|unnecessary|rather than|instead of|"
    r"willing(?:ness)? to learn|(?:can|will) (?:train|teach|learn)|"
    r"train(?:ing)?(?: in [\w ]{0,30})?(?: is| will be)? (?:provided|given))\b"
)
