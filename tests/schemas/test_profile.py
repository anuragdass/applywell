import unicodedata
from typing import get_args

import pytest
from pydantic import TypeAdapter, ValidationError

from applywell.schemas.profile import (
    CITIES_MAX_COUNT,
    COMPANIES_TO_AVOID_MAX_COUNT,
    EVIDENCE_MAX_LENGTH,
    ROLES_MAX_COUNT,
    SINGLE_VALUE_KINDS,
    SKIPPABLE_KINDS,
    BasicFact,
    FullName,
    JobPreferences,
    Level,
    Market,
    Markets,
    Phone,
    ProposableValue,
    ProposedFact,
    Residence,
    SkippableKind,
    SkippedQuestions,
    WorkEligibility,
    WorkEligibilityKind,
    work_eligibility_kind,
)
from applywell.schemas.profile_text import NAME_MAX_LENGTH, SHORT_NAME_MAX_LENGTH
from applywell.services.resume_text.cleaning import clean_text


@pytest.mark.parametrize(
    "name",
    [
        "Madonna",
        "Ana María O'Neill-Smith",
        "अनुराग दास",
        "সুমন",
        "王",
        "محمد",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        "क्\u200dष",
    ],
)
def test_a_name_in_any_script_is_kept_as_written(name: str) -> None:
    assert FullName(name=name).name == unicodedata.normalize("NFC", name)


def test_text_is_trimmed_composed_and_freed_of_invisible_characters() -> None:
    written = "\u202e  Ren\u0065\u0301\u200b \t\n Dupont\ufeff\u3164 "

    assert FullName(name=written).name == "Ren\u00e9 Dupont"
    assert Residence(city=" New\u00a0\u00a0York ", country=" us ") == Residence(
        city="New York", country="US"
    )


@pytest.mark.parametrize(
    "name",
    ["", "   ", "\u200c\u200d", "\u3164", "123", "---", "A\x00", "A\x07b", "A\ud800", "A\ue000"],
)
def test_a_name_without_a_letter_or_with_unstorable_characters_is_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        FullName(name=name)


@pytest.mark.parametrize(
    ("number", "country", "stored"),
    [
        ("(415) 555-2671", "US", "+14155552671"),
        ("415.555.2671", "US", "+14155552671"),
        ("1-415-555-2671", "US", "+14155552671"),
        ("415\u2013555\u20132671", "US", "+14155552671"),
        ("\u202a+1 415 555 2671\u202c", "US", "+14155552671"),
        ("98765 43210", "IN", "+919876543210"),
        ("09876543210", "IN", "+919876543210"),
        ("+91 98765-43210", "US", "+919876543210"),
    ],
)
def test_a_phone_number_is_stored_in_e164(number: str, country: str, stored: str) -> None:
    assert Phone.in_country(number, country).number == stored


def test_an_international_number_needs_no_country() -> None:
    assert Phone(number="+91 98765 43210").number == "+919876543210"


def test_a_national_number_without_a_country_is_refused() -> None:
    with pytest.raises(ValidationError, match="needs a country code"):
        Phone(number="(415) 555-2671")


@pytest.mark.parametrize(
    "number",
    [
        "",
        "12345",
        "+1 200 123 0101",
        "1800 FLOWERS",
        "call (415) 555-2671",
        "415-555-2671 ext. 12",
        "415-555-2671;ext=12",
        "415\x00555\x002671",
        "4" * 40,
    ],
)
def test_what_is_not_a_valid_phone_number_is_refused(number: str) -> None:
    with pytest.raises(ValidationError):
        Phone.in_country(number, "US")


@pytest.mark.parametrize("country", ["", "USA", "ZZ", "XK", "India"])
def test_only_an_assigned_country_code_is_accepted(country: str) -> None:
    with pytest.raises(ValidationError):
        Residence(city="Pune", country=country)


@pytest.mark.parametrize("markets", [[], ["uk"], ["us", "uk"], "us"])
def test_markets_are_a_non_empty_set_of_known_ones(markets: object) -> None:
    with pytest.raises(ValidationError):
        Markets.model_validate({"markets": markets})


def test_lengths_are_limited() -> None:
    assert FullName(name="a" * NAME_MAX_LENGTH)
    assert Residence(city="a" * SHORT_NAME_MAX_LENGTH, country="IN")
    assert ProposedFact(value=FullName(name="A"), evidence="a" * EVIDENCE_MAX_LENGTH)
    with pytest.raises(ValidationError):
        FullName(name="a" * (NAME_MAX_LENGTH + 1))
    with pytest.raises(ValidationError):
        Residence(city="a" * (SHORT_NAME_MAX_LENGTH + 1), country="IN")
    with pytest.raises(ValidationError):
        ProposedFact(value=FullName(name="A"), evidence="a" * (EVIDENCE_MAX_LENGTH + 1))


@pytest.mark.parametrize("limit", [NAME_MAX_LENGTH, SHORT_NAME_MAX_LENGTH, EVIDENCE_MAX_LENGTH])
def test_what_is_far_too_long_is_refused_before_it_is_cleaned(limit: int) -> None:
    padded = "a" + "\u200b" * (limit * 4)
    value: dict[str, object] = {"kind": "full_name", "name": "A"}
    if limit == NAME_MAX_LENGTH:
        value["name"] = padded
    if limit == SHORT_NAME_MAX_LENGTH:
        value = {"kind": "residence", "city": padded, "country": "IN"}
    evidence = padded if limit == EVIDENCE_MAX_LENGTH else "quote"

    with pytest.raises(ValidationError, match=f"at most {limit * 4} characters"):
        ProposedFact.model_validate({"value": value, "evidence": evidence})


def test_a_quote_from_cleaned_resume_text_is_accepted_as_it_is() -> None:
    resume = clean_text(
        "Jane Doe\n\uf095 +1 415 555 2671 \uf0e0 jane@example.com\x00\r\n"
        "\uf0b7 Led\tthe \ue000 team \U0001f680 \u0378 \u200b\ufb01nance"
    )

    for quote in (resume, *resume.split("\n")):
        assert ProposedFact(value=FullName(name="Jane"), evidence=quote).evidence == quote


@pytest.mark.parametrize(
    "evidence", ["\u200b", "\u200d", "\u202e\ufeff", "\u3164", "\ufe0f", "\uf095", " \u200c \n "]
)
def test_a_quote_with_nothing_to_read_is_refused(evidence: str) -> None:
    with pytest.raises(ValidationError, match="nothing to read"):
        ProposedFact(value=FullName(name="Jane"), evidence=evidence)


def test_markets_are_stored_in_one_order() -> None:
    markets = Markets(markets=frozenset({"us", "india"}))

    assert markets.model_dump(mode="json")["markets"] == ["india", "us"]


def test_evidence_keeps_the_layout_of_the_quote() -> None:
    proposed = ProposedFact(value=FullName(name="A"), evidence="  Jane\tDoe\nPune  ")

    assert proposed.evidence == "Jane\tDoe\nPune"


@pytest.mark.parametrize("evidence", ["", "  \n ", "Jane\x00", "Jane\ud800"])
def test_a_proposal_needs_a_storable_quote(evidence: str) -> None:
    with pytest.raises(ValidationError):
        ProposedFact(value=FullName(name="Jane"), evidence=evidence)


@pytest.mark.parametrize(
    "value",
    [
        FullName(name="Secret Person"),
        Phone(number="+14155552671"),
        Residence(city="Secretville", country="IN"),
        Markets(markets=frozenset({"india"})),
    ],
)
def test_a_value_does_not_show_in_its_repr(value: ProposableValue) -> None:
    proposed = ProposedFact(value=value, evidence="Secret quote")

    for shown in (repr(value), str(value), repr(proposed), str(proposed)):
        for field in value.model_dump(exclude={"kind"}).values():
            assert str(field) not in shown
        assert "Secret" not in shown


@pytest.mark.parametrize(
    "value",
    [
        {"kind": "full_name", "name": "Secret\x00Person"},
        {"kind": "full_name", "name": "Secret" * 100},
        {"kind": "phone", "number": "Secret"},
        {"kind": "residence", "city": "Secret", "country": "Secret"},
        {"kind": "markets", "markets": ["Secret"]},
        {"kind": "full_name", "name": "A", "nickname": "Secret"},
    ],
)
def test_a_validation_error_does_not_quote_what_was_refused(value: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as refused:
        ProposedFact.model_validate({"value": value, "evidence": "quote"})

    assert "Secret" not in str(refused.value)
    assert "Secret" not in repr(refused.value)


def test_every_declared_kind_belongs_to_a_model() -> None:
    models = (FullName, Phone, Residence, Markets, JobPreferences)
    kinds = {model.model_fields["kind"].default for model in models}

    assert set(SINGLE_VALUE_KINDS) <= kinds | set(get_args(WorkEligibilityKind.__value__))
    assert set(BasicFact) <= kinds


@pytest.mark.parametrize(
    ("number", "kind"),
    [("call me", "phone_characters"), ("9", "phone_unreadable"), ("12", "phone_invalid")],
)
def test_a_refused_phone_number_says_what_kind_of_problem_it_has(number: str, kind: str) -> None:
    with pytest.raises(ValidationError) as refused:
        Phone.in_country(number, "US")

    [error] = refused.value.errors()
    assert error["type"] == kind


def test_every_market_has_its_own_single_value_eligibility_kind() -> None:
    kinds = [work_eligibility_kind(market) for market in get_args(Market.__value__)]

    assert sorted(kinds) == sorted(get_args(WorkEligibilityKind.__value__))
    assert set(kinds) <= set(SINGLE_VALUE_KINDS)


@pytest.mark.parametrize("authorized", [True, False])
@pytest.mark.parametrize("needs_sponsorship", [True, False])
def test_every_pair_of_answers_is_accepted(authorized: bool, needs_sponsorship: bool) -> None:
    answer = WorkEligibility.for_market(
        "india", authorized=authorized, needs_sponsorship=needs_sponsorship
    )

    assert (answer.kind, answer.authorized, answer.needs_sponsorship) == (
        "work_eligibility_india",
        authorized,
        needs_sponsorship,
    )


@pytest.mark.parametrize("field", ["authorized", "needs_sponsorship"])
@pytest.mark.parametrize("given", [None, "Secret", "yes", "false", 0, 1, "missing"])
def test_an_answer_is_never_assumed_or_read_from_something_else(field: str, given: object) -> None:
    written: dict[str, object] = {
        "kind": "work_eligibility_us",
        "authorized": True,
        "needs_sponsorship": False,
    }
    if given == "missing":
        del written[field]
    else:
        written[field] = given

    with pytest.raises(ValidationError) as refused:
        WorkEligibility.model_validate(written)

    assert "Secret" not in str(refused.value)


def test_an_answer_does_not_show_in_its_repr() -> None:
    answer = WorkEligibility.for_market("us", authorized=True, needs_sponsorship=False)

    for shown in (repr(answer), str(answer)):
        assert "authorized" not in shown
        assert "needs_sponsorship" not in shown
        assert "True" not in shown
        assert "False" not in shown


@pytest.mark.parametrize("market", get_args(Market.__value__))
@pytest.mark.parametrize("as_data", [False, True])
def test_a_proposal_cannot_hold_an_eligibility_answer(market: Market, as_data: bool) -> None:
    answer = WorkEligibility.for_market(market, authorized=True, needs_sponsorship=False)
    value = answer.model_dump() if as_data else answer

    with pytest.raises(ValidationError, match="union_tag_invalid") as refused:
        ProposedFact.model_validate({"value": value, "evidence": "Secret quote"})

    assert "Secret" not in str(refused.value)


def test_only_what_is_asked_for_later_can_be_skipped() -> None:
    kind = TypeAdapter[SkippableKind](SkippableKind)

    assert [kind.validate_python(value) for value in SKIPPABLE_KINDS] == list(SKIPPABLE_KINDS)
    assert set(SKIPPABLE_KINDS) == {
        *get_args(WorkEligibilityKind.__value__),
        "job_preferences",
        "resume",
    }


@pytest.mark.parametrize("kind", [*BasicFact, "work_eligibility_uk"])
def test_a_question_of_basics_cannot_be_skipped(kind: str) -> None:
    with pytest.raises(ValidationError):
        SkippedQuestions.model_validate({"kinds": {kind}})


def preferences(**changes: object) -> JobPreferences:
    written: dict[str, object] = {
        "roles": ["Data Engineer"],
        "workplaces": ["remote"],
        "open_to_relocation": False,
    }
    return JobPreferences.model_validate(written | changes)


LISTS = [
    ("roles", ROLES_MAX_COUNT),
    ("cities", CITIES_MAX_COUNT),
    ("companies_to_avoid", COMPANIES_TO_AVOID_MAX_COUNT),
]


def test_preferences_need_only_a_role_a_workplace_and_a_word_on_relocation() -> None:
    stated = preferences()

    assert (stated.levels, stated.cities, stated.companies_to_avoid) == (frozenset(), (), ())


@pytest.mark.parametrize("field", [name for name, _ in LISTS])
@pytest.mark.parametrize(
    "entry",
    [
        "C++ Developer",
        ".NET Engineer",
        "डेटा इंजीनियर",
        "Développeur confirmé",
        "क्\u200dष",
    ],
)
def test_an_entry_in_any_script_or_with_symbols_is_kept_as_written(field: str, entry: str) -> None:
    stored = preferences(**{field: [entry]}).model_dump()[field]

    assert stored == (unicodedata.normalize("NFC", entry),)


@pytest.mark.parametrize("field", [name for name, _ in LISTS])
def test_entries_are_cleaned_and_a_repeat_is_kept_once_as_first_written(field: str) -> None:
    written = [
        " Zeta\u200b   Works ",
        "Caf\u0065\u0301",
        "zeta works",
        "CAF\u00c9",
        "ZETA\tWORKS",
        "Alpha",
        "ZetaWorks",
    ]

    stored = preferences(**{field: written}).model_dump()[field]

    assert stored == ("Zeta Works", "Caf\u00e9", "Alpha", "ZetaWorks")


@pytest.mark.parametrize(("field", "count"), LISTS)
def test_a_list_takes_up_to_its_limits_and_no_more(field: str, count: int) -> None:
    full = [f"Entry {number}" for number in range(count)]

    assert preferences(**{field: full * 4}).model_dump()[field] == tuple(full)
    assert preferences(**{field: ["a" * SHORT_NAME_MAX_LENGTH]})
    for too_much in ([*full, "One more"], ["a"] * (count * 4 + 1)):
        with pytest.raises(ValidationError) as refused:
            preferences(**{field: too_much})
        assert [error["loc"] for error in refused.value.errors()] == [(field,)]
    for too_long in (
        "a" * (SHORT_NAME_MAX_LENGTH + 1),
        "a" + "\u200b" * (SHORT_NAME_MAX_LENGTH * 4),
    ):
        with pytest.raises(ValidationError) as refused:
            preferences(**{field: ["Fine", too_long]})
        assert [error["loc"] for error in refused.value.errors()] == [(field, 1)]


@pytest.mark.parametrize("field", [name for name, _ in LISTS])
@pytest.mark.parametrize(
    "entry",
    ["", "   ", "\u200b\u202e", "++", "#!?", "123", "Secret\x00", "Secret\x07", "Secret\ue000", 7],
)
def test_an_entry_that_is_no_name_is_refused_at_its_place(field: str, entry: object) -> None:
    with pytest.raises(ValidationError) as refused:
        preferences(**{field: ["Fine", entry]})

    assert [error["loc"] for error in refused.value.errors()] == [(field, 1)]
    assert "Secret" not in str(refused.value)


@pytest.mark.parametrize(
    ("field", "given"),
    [
        ("roles", []),
        ("roles", "Secret"),
        ("levels", ["Secret"]),
        ("levels", "senior"),
        ("workplaces", []),
        ("workplaces", ["Secret"]),
        ("cities", None),
        ("open_to_relocation", "yes"),
        ("open_to_relocation", 1),
        ("open_to_relocation", None),
        ("salary", "Secret"),
    ],
)
def test_refused_preferences_name_the_field_and_not_the_value(field: str, given: object) -> None:
    with pytest.raises(ValidationError) as refused:
        preferences(**{field: given})

    assert {error["loc"][0] for error in refused.value.errors()} == {field}
    assert "Secret" not in str(refused.value)


@pytest.mark.parametrize("field", ["roles", "workplaces", "open_to_relocation"])
def test_what_has_no_default_is_never_assumed(field: str) -> None:
    written = preferences().model_dump()
    del written[field]

    with pytest.raises(ValidationError) as refused:
        JobPreferences.model_validate(written)

    assert [error["loc"] for error in refused.value.errors()] == [(field,)]


def test_every_level_and_workplace_is_accepted_and_stored_in_one_order() -> None:
    levels = get_args(Level.__value__)

    stored = preferences(levels=levels, workplaces=["remote", "onsite", "hybrid"]).model_dump(
        mode="json"
    )

    assert stored["levels"] == sorted(levels)
    assert stored["workplaces"] == ["hybrid", "onsite", "remote"]


def test_preferences_do_not_show_in_their_repr() -> None:
    stated = preferences(
        roles=["Secret role"],
        levels=["senior"],
        cities=["Secretville"],
        companies_to_avoid=["Secret Company"],
    )

    for shown in (repr(stated), str(stated)):
        for hidden in ("Secret", "senior", "remote", "False"):
            assert hidden not in shown


@pytest.mark.parametrize("as_data", [False, True])
def test_a_proposal_cannot_hold_preferences(as_data: bool) -> None:
    stated = preferences(roles=["Secret role"])
    value = stated.model_dump() if as_data else stated

    with pytest.raises(ValidationError, match="union_tag_invalid") as refused:
        ProposedFact.model_validate({"value": value, "evidence": "Secret quote"})

    assert "Secret" not in str(refused.value)


@pytest.mark.parametrize("field", [name for name, _ in LISTS])
@pytest.mark.parametrize(
    ("first", "again"),
    [("Stra\u00dfe", "STRASSE"), ("\u0390", "\u03aa\u0301")],
)
def test_a_repeat_is_known_however_its_case_is_written(field: str, first: str, again: str) -> None:
    stored = preferences(**{field: [first, again]}).model_dump()[field]

    assert stored == (first,)


@pytest.mark.parametrize("field", [name for name, _ in LISTS])
@pytest.mark.parametrize(
    "entries",
    [["+++"], ["", ""], ["a" * (SHORT_NAME_MAX_LENGTH + 1)]],
)
def test_entries_that_are_all_refused_are_not_also_called_missing(
    field: str, entries: list[str]
) -> None:
    with pytest.raises(ValidationError) as refused:
        preferences(**{field: entries})

    assert [error["loc"] for error in refused.value.errors()] == [
        (field, place) for place in range(len(entries))
    ]
