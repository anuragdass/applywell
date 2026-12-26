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
