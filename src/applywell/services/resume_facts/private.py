"""Blanks what is private in a resume, keeping every line's number and length.

Two groups. Labelled personal details are never needed, so they go before anything reads the
resume. Statements about visas, the right to work or pay also name ordinary work, so only a clear
statement about the person counts, and it is kept out of the facts and their evidence.

A detail is a label where a field starts, followed by a value of its shape. Only those two are
blanked: what has another shape is left alone, even at the price of missing an unusual wording.
"""

import re

_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_NUMERIC_DATE = r"\d{1,2} ?[/.-] ?\d{1,2} ?[/.-] ?\d{2,4}|\d{4} ?[/.-] ?\d{1,2} ?[/.-] ?\d{1,2}"
_FULL_DATE = (
    rf"(?:{_NUMERIC_DATE}|{_DAY}[ .-]*(?:of )?{_MONTH}[ ,.'-]*\d{{2,4}}"
    rf"|{_MONTH}\.? *{_DAY}\b,? *\d{{4}})(?![\w/])"
)
_DATE = (
    rf"(?:{_NUMERIC_DATE}"
    rf"|{_DAY}[ .-]*(?:of )?{_MONTH}(?:[ ,.'-]*\d{{2,4}})?"
    rf"|{_MONTH}\.?(?: *{_DAY}\b,?)? *'?\d{{2,4}}"
    r"|(?:19|20)\d\d)(?![\w/])"
)
_AGE = (
    r"(?:1[4-9]|[2-9]\d)"
    r"(?: ?(?:years?|yrs?)\b(?: old| of age)?|(?![\w/+%-]))"
)
_GENDER = r"male|female|m|f|other|non-binary|transgender"
_MARITAL = r"single|married|unmarried|divorced|widowed|separated"
_RELIGION = (
    r"hindu(?:ism)?|muslim|islam|christian(?:ity)?|sikh(?:ism)?|jain(?:ism)?|buddhis[tm]"
    r"|jewish|judaism|parsi|zoroastrian|catholic|protestant|atheist|agnostic"
)
_NATIONALITY = (
    r"indian|american|british|canadian|australian|chinese|nepal(?:i|ese)|bangladeshi"
    r"|pakistani|sri lankan|filipino|german|french|italian|spanish|irish|dutch|nigerian|kenyan"
    r"|ghanaian|egyptian|south african|mexican|brazilian|japanese|korean|vietnamese"
    r"|usa?|u\.s\.(?:a\.?)?"
)
_CASTE = r"general|obc|sc/st|sc|st|ews"

_DATE_LABEL = r"(?:date of birth|birth ?date|d\.?o\.?b\.?|born(?: on| in)?)"
_PARENT_LABEL = r"(?:(?:father|mother|husband|spouse)(?:['\u2019]?s)? name|[sd]/o\.?)"
_IDENTITY_LABEL = (
    r"(?:(?:passport|aadhaa?r|(?-i:PAN|SSN)|social security|national (?:id|insurance)|identity"
    r"|voter id|driving licen[cs]e)(?: card)?(?: no\.?| number| #)?)"
)
_ANY_LABEL = (
    rf"(?:{_DATE_LABEL}|{_PARENT_LABEL}|{_IDENTITY_LABEL}|aged?|gender|sex"
    r"|(?:marital|civil) status|religion|caste|nationality|citizenship)"
)
# A colon or a dash, or only space, in which case more has to show that this is a label.
_BY = r"(?:[ \t]*[:\u2013-]+[ \t]*|(?P<bare>[ \t]+))"
# What ends a value that nothing but space ties to its label.
_BOUNDARY = (
    r"\.?(?:[ \t]*(?:$|[|;,()\u2022\u00b7])|\t| {2}"
    rf"|[ \t]+{_ANY_LABEL}(?![\w-]))"
)
_CONTACT_LABEL = r"(?:mobile|phone|e-?mail|contact|address|tel)"
# What a details table puts beside a value: a contact's label and number, or an email address.
_CONTACT_AFTER = (
    rf"(?:{_CONTACT_LABEL}(?: no\.?| number)?[ \t]*(?::|\+?\d)|(?:e-?mail[ \t]+)?[^\s@]+@)"
)
# A word that runs on in small letters describes something else, as in "American history". A label
# or an email address that follows does not.
_NO_PROSE_AFTER = rf"(?![ \t]+(?!{_ANY_LABEL}(?![\w-])|{_CONTACT_AFTER})(?-i:[a-z]))"
# Digits alone, or a letter set apart from them, also count things in ordinary work.
_IDENTITY_NUMBER = (
    r"(?:(?:[a-z]{1,5}-?\d{4,}[a-z]?|\d{3}-\d{2}-\d{4}|\d{4}[ -]\d{4}[ -]\d{4})(?!\w)"
    rf"|(?:[a-z] \d{{7,8}}|\d{{6,}})(?!\w){_NO_PROSE_AFTER})"
)
_NAME_WORD = (
    rf"(?(bare)(?-i:(?![a-z])))(?!(?:{_CONTACT_LABEL}|languages?)\b)"
    rf"(?!{_ANY_LABEL}(?![\w-]))(?![^\s,;|()]*[@:\d/])[^\W\d_][^\s,;|()\u2022\u00b7]*"
)


def _rule(label: str, value: str, *, strong: bool = False) -> re.Pattern[str]:
    """A strong value, such as a date, shows by itself what it is."""
    end = "" if strong else f"(?(bare)(?={_BOUNDARY}))"
    return re.compile(rf"{label}{_BY}{value}{end}", re.IGNORECASE)


def _word_rule(label: str, words: str) -> re.Pattern[str]:
    return _rule(label, rf"(?:{words})(?![\w/-]){_NO_PROSE_AFTER}")


_DETAILS = (
    _rule(_DATE_LABEL, _DATE, strong=True),
    _rule(_IDENTITY_LABEL, _IDENTITY_NUMBER, strong=True),
    _rule(_PARENT_LABEL, rf"{_NAME_WORD}(?: {_NAME_WORD}){{0,5}}", strong=True),
    _rule(r"aged?", _AGE),
    _word_rule(r"(?:gender|sex)", _GENDER),
    _word_rule(r"(?:marital|civil) status", _MARITAL),
    _word_rule(r"religion", _RELIGION),
    _word_rule(r"caste", _CASTE),
    _word_rule(r"(?:nationality|citizenship)", rf"(?:{_NATIONALITY})(?: citizen)?"),
    # These say what they are without a label, when they fill a whole field.
    re.compile(
        r"(?:(?:fe)?male|married|unmarried|divorced|widowed)"
        r"(?=\.?[ \t]*(?:$|[|;,()\u2022\u00b7]))",
        re.IGNORECASE,
    ),
    # "Single" also opens a list of kinds, as in "Single, Double and Triple".
    re.compile(r"single(?=\.?[ \t]*(?:$|[|;()\u2022\u00b7]))", re.IGNORECASE),
)
# A birth date's own label and a full date cannot be mistaken, wherever in a line they stand.
_BIRTH_DATE_ANYWHERE = re.compile(
    rf"(?<![\w-])(?:date of birth|d\.?o\.?b\.?){_BY}{_FULL_DATE}", re.IGNORECASE
)
_LIST_MARK = r"[-*\u2013\u2014\u25aa\u25cf\u25e6]"
# A colon alone opens no field. A list mark after it does under a heading of personal details only,
# as elsewhere it lists ordinary work: "Rooms: - Single".
_PERSONAL_HEADING = (
    r"(?<![\w-])(?<!\w )(?:personal(?: (?:info(?:rmation)?|details|data))?|bio[- ]?data)"
)
_FIELD_START = re.compile(
    rf"(?:{_PERSONAL_HEADING}[ \t]*:[ \t]*{_LIST_MARK}|^|[|;,(\u2022\u00b7\t]| {{2}})"
    rf"[ \t]*(?:{_LIST_MARK}[ \t]*)?",
    re.IGNORECASE,
)
_BETWEEN_DETAILS = re.compile(r"[ \t.]*")
_LABEL_ALONE = re.compile(rf"[\W_]*(?P<label>{_ANY_LABEL})[ \t]*[:\u2013-]*[ \t]*", re.IGNORECASE)

# The parts one statement can fill, read across wide gaps and then between them.
_CLAUSES = tuple(re.compile(rf"(?:[^|;,()\u2022\u00b7{gap}\n]|,(?=\d))+") for gap in ("", r"\t"))
_PLACE = r"[A-Za-z. ]{2,30}?"
_VISA_KIND = (
    r"(?:u\.?s\.?a?|uk|h-?1b|h-?4|f-?1|l-?[12]|o-?1|j-?1|tn|tier ?\d|schengen|student|work"
    r"|dependent|spouse|business)"
)
# What may follow the kind of a visa. Anything else is a job at a company called Visa.
_VISA_ENDING = (
    r"(?:[ -](?:stem )?(?:opt|cpt|ead))?(?: visa| permit)?(?: holder)?(?: sponsorship)?"
    r"(?: (?:not )?(?:required|needed))?(?: (?:valid )?(?:till|until|to|through) .*)?"
    rf"(?: {_CONTACT_AFTER}.*)?"
)
_COUNTRY = r"(?:india|the united states|the usa?|usa?|the uk|uk|united kingdom|canada|australia)"
_MONEY = r"(?:[$\u00a3\u20ac\u20b9]|rs\.? ?|inr |usd |gbp )"
# Work can also be about needing sponsorship, so only these may follow that.
_SPONSORSHIP_END = (
    r"(?: now(?: (?:or|and) (?:in the )?future)?| in (?:the )?future)?"
    rf"(?: (?:to work )?in {_COUNTRY})?"
)
# A table's next cell can follow pay or sponsorship: a contact, or a place's one name.
_NEXT_CELL = rf"(?: (?:{_CONTACT_AFTER}.*|(?:address )?(?-i:[A-Z][a-z]+)))?"
_STATEMENT = re.compile(
    r"(?:(?:i am|i'm|i) )?(?:"
    rf"(?:legally )?(?:authori[sz]ed|eligible|permitted|entitled) to work(?: (?:in|for) {_PLACE})?"
    r"(?: without (?:visa )?sponsorship)?"
    rf"|(?:(?:have|has) )?(?:the )?(?:full )?right to work(?: in {_PLACE})?"
    rf"|work authori[sz](?:ation|ed)(?: in {_PLACE}| *[:\-\u2013].*)?"
    # That sponsorship is not needed is never work history, whatever follows.
    r"|(?:no |(?:do(?:es)? not|don't) (?:require|need) )(?:visa |h-?1b )?sponsorship(?: .*)?"
    r"|(?:requires? |needs? |will (?:require|need) )(?:visa |h-?1b )?sponsorship"
    rf"{_SPONSORSHIP_END}{_NEXT_CELL}"
    r"|(?:visa |h-?1b )?sponsorship (?:is )?(?:not )?(?:required|needed)"
    r"|(?:visa |h-?1b )?sponsorship(?: required| needed)? *[:\-\u2013] *"
    r"(?:not required|not needed|required|needed|yes|no)"
    rf"|(?:(?:valid|current|holds?|holding|on)(?: an?)? )(?:{_VISA_KIND} )?visa(?: holder)?"
    rf"|{_VISA_KIND} visa(?: holder)?(?: (?:valid )?(?:till|until|to) .*)?"
    r"|visa(?: status| type)? *[:\-\u2013] *"
    rf"(?:{_VISA_KIND}|valid|yes|no|not required){_VISA_ENDING}"
    r"|f-?1[ -](?:stem )?(?:opt|cpt)(?: ead)?|stem opt|h-?4[ -]ead"
    r"|(?:gc|green card|h-?1b|ead)(?: ead)? holder|green card"
    r"|(?:us|u\.s\.a?\.?|uk|eu|indian|american|british|canadian|australian)"
    r" (?:citizen|national|permanent resident)"
    rf"|permanent resident(?: of {_COUNTRY})?|citizen of {_COUNTRY}"
    r"|(?:(?:valid|have|holds?)(?: an?)? )?(?:[\w.]+ )?work permit(?: holder)?"
    r"(?: (?:valid )?(?:till|until|to) .*)?"
    r"|work permit *[:\-\u2013].*"
    # After a colon or "current" any number is pay; after a bare "salary" it needs money or a unit.
    r"|(?:(?:current|expected|last drawn) (?:ctc|salary)(?: expectations?)?"
    r"|(?:[ce]?ctc|salary)(?: expectations?)?(?= *[:\-\u2013]))"
    rf"(?: *[:\-\u2013] *| (?:of |is )?)(?:(?:{_MONEY} ?)?\d.*|negotiable{_NEXT_CELL})"
    rf"|(?:[ce]?ctc|salary) (?:of )?"
    rf"(?:{_MONEY}\d.*|\d[\d,.]* ?(?:lpa|lakhs?|k|per annum|p\.?a\.?)\b.*)"
    r"|\d+(?:\.\d+)? ?lpa"
    r")",
    re.IGNORECASE,
)
_AROUND_A_CLAUSE = " \t-*\u2013\u25aa\u25cf\u25e6.!"


# Wider than what is blanked: a field whose whole label is one of these is kept from the call that
# takes lists apart. A label that also names work, such as "Visa" or "Salary", is judged with its
# value, as above.
_PRIVATE_LABEL = (
    r"(?:date of birth|birth ?date|d\.?o\.?b\.?|born|gender|sex|(?:marital|civil) status|religion"
    r"|caste|gotra|blood group|nationality|citizenship(?: status)?|residency status"
    r"|(?:passport|aadhaa?r|(?-i:PAN|SSN)|social security|national (?:id|insurance)|voter id"
    r"|driving licen[cs]e)(?: card)?(?: no\.?| number| #)?"
    r"|(?:father|mother|husband|wife|spouse)(?:['\u2019]?s)?(?: name)?|[sd]/o\.?|age"
    r"|visa (?:status|type)|work permit(?: status)?|green card|right to work"
    r"|work authori[sz]\w*(?: status)?|(?:eligible|authori[sz]ed)(?: to work)?"
    r"|sponsorship (?:required|needed)|(?:current|expected|last drawn) (?:salary|ctc)|[ce]ctc"
    r"|stipend)"
)
_FIELD_BEGINS = re.compile(r"(?:^|[,;|(:\t\u2022\u00b7])[ \t\u2022\u25aa\u25cf\u25e6*\u2013-]*")
# What stands between a label and its value: a colon, a gap, a table's bar, a slash or a dash.
_BETWEEN = r" *(?:[ \t]*[:|\t]| / | [-\u2013] )[ \t]*[^\s|]"
_LABEL_AND_VALUE = re.compile(rf"{_PRIVATE_LABEL}{_BETWEEN}", re.IGNORECASE)
# A value that says what it is, with no label before it.
_PRIVATE_VALUE = re.compile(
    r"(?:(?:male|female|single|married|unmarried|divorced|widowed) *(?=$|[,;|)\t.\u2022\u00b7])"
    r"|\d{1,2} ?(?:years?|yrs?) old\b)",
    re.IGNORECASE,
)
_AMBIGUOUS_LABEL = r"(?:visa|salary|ctc|sponsorship|work permit)"
_AMBIGUOUS_GAP = re.compile(rf"({_AMBIGUOUS_LABEL})([ \t]*)[\t|]", re.IGNORECASE)
_AMBIGUOUS_LABEL_AND_VALUE = re.compile(rf"{_AMBIGUOUS_LABEL}{_BETWEEN}", re.IGNORECASE)
_PART_END = re.compile(r"[;|\t\u2022\u00b7]")
_FIELD_END = re.compile(r"[,;|(\t\u2022\u00b7]")
_FIRST_FIELD = re.compile(r"[^,;|)\t\u2022\u00b7]*")
_LAST_OF_A_COMMA_LIST = re.compile(r",[^,;|:(\t\u2022\u00b7]*$")
_WORDS_IN_A_PRIVATE_VALUE = 2


def private_parts(line: str) -> list[tuple[int, int]]:
    """Where the line's fields stand that are written as a private label and its value."""
    # A gap or bar after a label that also names work is read as its colon: the value decides.
    flat = _AMBIGUOUS_GAP.sub(r"\1\2:", line).replace("\t", " ")
    kept = _kept_of(flat)
    last_taken = max((at for at, char in enumerate(flat) if kept[at] != char), default=-1)
    parts: list[tuple[int, int]] = []
    done = 0
    for begins in _FIELD_BEGINS.finditer(line):
        start = begins.end()
        if start < done or start >= len(line):
            continue
        if found := _LABEL_AND_VALUE.match(line, start) or _PRIVATE_VALUE.match(line, start):
            value = found.end() - 1
        # What follows a label's colon is read as the start of a line is: "Nationality Indian".
        elif line[: begins.end()].rstrip().endswith(":") and (detail := _detail_at(line, start)):
            value = detail.end() - 1
        elif _AMBIGUOUS_LABEL_AND_VALUE.match(line, start) and last_taken >= start:
            value = last_taken
        elif kept[start] != flat[start]:
            value = start
            while value + 1 < len(line) and (
                kept[value + 1] != flat[value + 1] or flat[value] == " "
            ):
                value += 1
        else:
            continue
        # A comma can stand inside a value, so only a wider break ends a private part.
        end = _PART_END.search(line, value + 1)
        done = end.start() if end else len(line)
        parts.append((start, done))
    return parts


def is_split_private_detail(before: str, line: str) -> bool:
    """Whether the end of one line and the start of the next are one private detail."""
    tail = _FIELD_END.split(before)[-1].strip()
    first = _FIRST_FIELD.match(line)
    head = first.group().strip() if first else ""
    if not tail or _kept_of(tail) != tail:
        return False
    if not _kept_of(f"{tail} {head}").startswith(tail):
        return True
    # An entry of a comma list is no label: "Wok, Oven, Pan".
    # A value that wrapped, such as "July 4", has a digit, or nothing left once blanked.
    wrapped_value = not any(map(str.isalpha, head)) or any(map(str.isdigit, head))
    if _LAST_OF_A_COMMA_LIST.search(before) and not wrapped_value:
        return False
    label = re.fullmatch(_PRIVATE_LABEL, tail.rstrip(" :"), re.IGNORECASE)
    return label is not None and len(head.split()) <= _WORDS_IN_A_PRIVATE_VALUE


def _kept_of(text: str) -> str:
    """The text with what is blanked or left out of the facts as spaces, at the same length."""
    return without_statements(_without_details(text))


def without_personal_details(text: str) -> str:
    written = text.split("\n")
    lines = [_without_details(line) for line in written]
    label = ""
    for number, line in enumerate(written):
        if label and line.strip():
            if _is_value_of(label, line):
                lines[number] = " " * len(line)
            label = ""
        if alone := _LABEL_ALONE.fullmatch(line):
            label = alone["label"]
    return "\n".join(lines)


def without_statements(text: str) -> str:
    for clause in _CLAUSES:
        text = clause.sub(_blanked_statement, text)
    return text


def is_statement(value: str) -> bool:
    return _STATEMENT.fullmatch(value.strip(_AROUND_A_CLAUSE)) is not None


def _detail_at(line: str, start: int) -> re.Match[str] | None:
    return next(filter(None, (rule.match(line, start) for rule in _DETAILS)), None)


def _without_details(line: str) -> str:
    kept = list(line)
    done = 0
    for field in _FIELD_START.finditer(line):
        start = field.end()
        # A table row can arrive as one line: after a detail the next one may start at once.
        while start >= done and (detail := _detail_at(line, start)):
            done = detail.end()
            kept[start:done] = " " * (done - start)
            after = _BETWEEN_DETAILS.match(line, done)
            start = after.end() if after else done
    for birth in _BIRTH_DATE_ANYWHERE.finditer(line):
        kept[birth.start() : birth.end()] = " " * len(birth.group())
    return "".join(kept)


def _is_value_of(label: str, line: str) -> bool:
    """In a table of two columns a value can stand on the line under its label."""
    joined = f"{label} {line.strip()}"
    detail = _detail_at(joined, 0)
    return detail is not None and not joined[detail.end() :].strip(" .")


def _blanked_statement(clause: re.Match[str]) -> str:
    words = clause.group()
    return " " * len(words) if is_statement(words.replace("\t", " ")) else words
