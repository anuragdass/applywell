from time import monotonic

import pytest

from applywell.schemas.profile import JobPreferences, JobPreferencesForm
from applywell.web.job_preferences_form import (
    CHOOSE_LEVELS,
    CHOOSE_WORKPLACE,
    NO_ROLE,
    SAY_WHETHER_TO_MOVE,
    check_job_preferences,
    filled_job_preferences_form,
)
from applywell.web.refused_form import RefusedForm

VALID: dict[str, object] = {
    "roles": "Backend engineer",
    "workplaces": ("remote",),
    "open_to_relocation": "no",
}


def check(**changes: object) -> JobPreferences | RefusedForm:
    return check_job_preferences(JobPreferencesForm.model_validate({**VALID, **changes}))


def accepted(**changes: object) -> JobPreferences:
    checked = check(**changes)
    assert isinstance(checked, JobPreferences)
    return checked


def refused(**changes: object) -> dict[str, tuple[str, ...]]:
    checked = check(**changes)
    assert isinstance(checked, RefusedForm)
    return checked.errors


def quoted(text: str) -> str:
    return f"“\u2068{text}\u2069”"


def numbered(count: int, word: str = "Role") -> str:
    return "\n".join(f"{word} {number}" for number in range(count))


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_each_line_is_one_entry_and_blank_lines_are_dropped(end: str) -> None:
    roles = end.join(["", "Engineer, Backend", "   ", "Data analyst", ""])

    assert accepted(roles=roles).roles == ("Engineer, Backend", "Data analyst")


def test_the_same_entry_in_other_capitals_is_kept_once() -> None:
    preferences = accepted(roles="Designer\nDESIGNER", cities="Pune\npune")

    assert (preferences.roles, preferences.cities) == (("Designer",), ("Pune",))


def test_nothing_ticked_and_nothing_listed_where_optional_is_accepted() -> None:
    preferences = accepted(cities="\n \n", companies_to_avoid="")

    assert preferences.levels == frozenset()
    assert preferences.cities == preferences.companies_to_avoid == ()


def test_every_missing_answer_is_named_in_screen_order() -> None:
    errors = refused(roles=" \n ", workplaces=(), open_to_relocation="")

    assert list(errors.items()) == [
        ("roles", (NO_ROLE,)),
        ("workplaces", (CHOOSE_WORKPLACE,)),
        ("open_to_relocation", (SAY_WHETHER_TO_MOVE,)),
    ]


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"levels": ("wizard",)}, "levels", CHOOSE_LEVELS),
        ({"workplaces": ("moon",)}, "workplaces", CHOOSE_WORKPLACE),
        ({"workplaces": ("remote", "moon")}, "workplaces", CHOOSE_WORKPLACE),
        ({"open_to_relocation": "maybe"}, "open_to_relocation", SAY_WHETHER_TO_MOVE),
    ],
)
def test_a_forged_choice_is_refused(changes: dict[str, object], field: str, message: str) -> None:
    assert refused(**changes) == {field: (message,)}


def test_a_wrong_line_is_named_by_number_and_text_with_blank_lines_counted() -> None:
    errors = refused(
        roles="Backend engineer\n\n12345\n" + "a" * 101,
        cities="Pune\nNa\x00shik",
        companies_to_avoid="\n99",
    )

    assert errors == {
        "roles": (
            f"Line 3 of your roles, {quoted('12345')}, has no letters. "
            "Write it in words, or delete the line.",
            f"Line 4 of your roles, {quoted('a' * 40 + '…')}, is longer than 100 characters. "
            "Shorten it.",
        ),
        "companies_to_avoid": (
            f"Line 2 of your companies to avoid, {quoted('99')}, has no letters. "
            "Write it in words, or delete the line.",
        ),
        "cities": (
            f"Line 2 of your cities, {quoted('Nashik')}, has a character that cannot be saved. "
            "Type the line again.",
        ),
    }


def test_the_text_tells_the_entry_apart_when_long_entries_above_it_wrap() -> None:
    roles = "Senior data platform engineer\nMachine learning operations engineer\n2024"

    assert refused(roles=roles)["roles"] == (
        f"Line 3 of your roles, {quoted('2024')}, has no letters. "
        "Write it in words, or delete the line.",
    )


@pytest.mark.parametrize(
    ("typed", "shown"),
    [
        ('</> & "1"', '</> & "1"'),
        ("\u202e12\u200b34\u2069", "1234"),
        ("\u05f3 \u060c", "\u05f3 \u060c"),
        ("1" * 40, "1" * 40),
        ("1" * 39 + " 2", "1" * 39 + "…"),
    ],
    ids=["markup", "hidden and turning", "right to left", "as long as shown", "cut at a space"],
)
def test_a_quoted_entry_is_cleaned_shortened_and_kept_apart(typed: str, shown: str) -> None:
    assert refused(roles=typed)["roles"] == (
        f"Line 1 of your roles, {quoted(shown)}, has no letters. "
        "Write it in words, or delete the line.",
    )


def test_a_line_with_nothing_to_see_is_named_by_its_number_alone() -> None:
    assert refused(roles="\u200b\u202e")["roles"] == (
        "Line 1 of your roles has no letters. Write it in words, or delete the line.",
    )
    assert refused(roles="\u200b\n2")["roles"] == (
        f"Lines 1 and 2 ({quoted('2')}) of your roles have no letters. "
        "Write them in words, or delete those lines.",
    )


def test_a_quoted_entry_does_not_show_when_the_refusal_is_written_out() -> None:
    checked = check(roles="Glassblower\n20931")

    assert "20931" not in repr(checked)


@pytest.mark.parametrize(
    "character", ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
)
def test_only_what_a_text_box_breaks_a_line_at_starts_a_new_entry(character: str) -> None:
    role = f"Data{character}analyst"

    assert accepted(roles=role).roles == ("Data analyst",)
    assert refused(roles=f"{role}\n2024")["roles"] == (
        f"Line 2 of your roles, {quoted('2024')}, has no letters. "
        "Write it in words, or delete the line.",
    )


def test_a_line_far_over_the_length_is_called_too_long() -> None:
    assert refused(roles="a" * 5000) == {
        "roles": (
            f"Line 1 of your roles, {quoted('a' * 40 + '…')}, is longer than 100 characters. "
            "Shorten it.",
        )
    }


def named(number: int) -> str:
    return f"{number} ({quoted(str(number))})"


@pytest.mark.parametrize(
    ("wrong", "listed"),
    [
        (2, f"{named(1)} and {named(2)}"),
        (3, f"{named(1)}, {named(2)} and {named(3)}"),
        (4, f"{named(1)}, {named(2)}, {named(3)} and 1 more"),
        (9, f"{named(1)}, {named(2)}, {named(3)} and 6 more"),
    ],
)
def test_many_wrong_lines_make_one_message_naming_the_first_few(wrong: int, listed: str) -> None:
    roles = "\n".join(str(number) for number in range(1, wrong + 1))

    assert refused(roles=roles)["roles"] == (
        f"Lines {listed} of your roles have no letters. "
        "Write them in words, or delete those lines.",
    )


@pytest.mark.parametrize(
    ("line", "shown", "message"),
    [
        ("a" * 101, "a" * 40 + "…", "are longer than 100 characters. Shorten them."),
        ("a\x00", "a", "have characters that cannot be saved. Type those lines again."),
    ],
)
def test_each_kind_of_problem_is_worded_for_many_lines(line: str, shown: str, message: str) -> None:
    named = f"1 ({quoted(shown)}) and 2 ({quoted(shown)})"

    assert refused(cities=f"{line}\n{line}") == {
        "cities": (f"Lines {named} of your cities {message}",)
    }


@pytest.mark.parametrize(
    ("field", "most", "plural"),
    [("roles", 10, "roles"), ("cities", 20, "cities"), ("companies_to_avoid", 100, "companies")],
)
def test_the_most_entries_are_accepted_and_one_more_is_not(
    field: str, most: int, plural: str
) -> None:
    accepted(**{field: numbered(most)})

    assert refused(**{field: numbered(most + 1)}) == {
        field: (f"Enter no more than {most} {plural}.",)
    }


@pytest.mark.parametrize("line", ["a", "1", "a" * 101])
def test_a_very_long_list_is_refused_by_its_count_and_quickly(line: str) -> None:
    started = monotonic()

    errors = refused(companies_to_avoid=f"{line}\r\n" * 100_000)

    assert monotonic() - started < 2
    assert errors == {"companies_to_avoid": ("Enter no more than 100 companies.",)}


def test_saved_preferences_fill_the_form_so_that_saving_it_changes_nothing() -> None:
    preferences = accepted(
        roles="Backend engineer\nData analyst",
        levels=("senior", "entry"),
        workplaces=("onsite", "remote"),
        cities="Pune",
        open_to_relocation="yes",
        companies_to_avoid="Initech",
    )

    assert check_job_preferences(filled_job_preferences_form(preferences)) == preferences


def test_without_saved_preferences_the_form_is_empty() -> None:
    assert filled_job_preferences_form(None) == JobPreferencesForm()
