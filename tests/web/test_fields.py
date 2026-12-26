import re

import pytest
from jinja2 import TemplateRuntimeError, UndefinedError

from applywell.web.templating import WEB_DIRECTORY, environment
from tests.web.markup import Element, assert_ids_are_distinct, element, elements

TEMPLATES = WEB_DIRECTORY / "templates"
HAND_WRITTEN = re.compile(r"<(?:input|select|textarea|label|fieldset|legend)\b", re.IGNORECASE)
PLACES = '{"us": "United States", "india": "India"}'


def render(call: str, content: str = "") -> str:
    source = '{% import "macros/forms.html" as forms %}'
    if content:
        source += "{% call forms." + call + " %}" + content + "{% endcall %}"
    else:
        source += "{{ forms." + call + " }}"
    return environment.from_string(source).render()


def with_tag(page: str, tag: str) -> list[Element]:
    return [item for item in elements(page) if item.tag == tag]


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ('text_field("name", "")', "needs a label"),
        ('text_field("name", "  ")', "needs a label"),
        ('long_text("answer", none)', "needs a label"),
        (f'select("country", "", {PLACES}, "Choose")', "needs a label"),
        (f'select("country", "Country", {PLACES}, "")', "ask for a choice"),
        ('password_field("password", "Password", "on")', "current or a new one"),
        (f'checkboxes("markets", " ", {PLACES})', "needs a legend"),
        (f'checkboxes("markets", "Where?", {PLACES}, selected="us")', "a list of what is ticked"),
        ('checkboxes("markets", "Where?", {})', "something to choose from"),
        ('radios("place", "Where?", {"us": "United States"})', "something to choose from"),
        ('checkbox("later", " ")', "needs a label"),
        ('yes_no("visa", "")', "needs a legend"),
        ('text_field("name", "Name", disabled_reason=" ")', "needs a reason"),
        ('yes_no("visa", "Visa?", disabled_reason="")', "needs a reason"),
        ('text_field("name", "Name", readonly=true, errors=("Wrong.",))', "read-only field"),
        ('error_summary({"name": ()}, "Save")', "something to correct"),
    ],
)
def test_a_field_that_would_leave_a_person_guessing_fails(call: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        render(call)


@pytest.mark.parametrize(
    ("call", "missing"),
    [
        ('text_field("name")', "label"),
        ('email_field("email")', "label"),
        ('yes_no("visa")', "legend"),
        (f'radios("place", options={PLACES})', "legend"),
        (f'select("country", options={PLACES}, placeholder="Choose")', "label"),
    ],
)
def test_a_forgotten_label_or_legend_fails(call: str, missing: str) -> None:
    with pytest.raises(UndefinedError, match=missing):
        render(call)


def test_a_group_of_fields_needs_a_legend() -> None:
    with pytest.raises(TemplateRuntimeError, match="needs a legend"):
        render('field_group("contact", "")', "Fields")


@pytest.mark.parametrize(
    ("call", "content", "message"),
    [
        ('form("", "/save", "token")', "Fields", "needs an id"),
        ('form("save", "/save", none)', "Fields", "needs its token"),
        (
            'form("save", "/save", "token")',
            '{{ forms.text_field("name", "Name") }}{{ forms.email_field("name", "Email") }}',
            "uses an id twice: name",
        ),
        (
            'form("save", "/save", "token")',
            '{{ forms.yes_no("visa", "Visa?") }}{{ forms.text_field("visa-option-2", "Why?") }}',
            "uses an id twice: visa-option-2",
        ),
    ],
)
def test_a_form_that_cannot_work_fails(call: str, content: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        render(call, content)


def test_a_form_carries_its_token_and_what_a_person_typed_cannot_break_it() -> None:
    typed = '<b id="note"> id="note"'
    page = environment.from_string(
        '{% import "macros/forms.html" as forms %}'
        '{% call forms.form("save", "/save", "the-token") %}'
        '{{ forms.long_text("note", "Note", value=typed) }}'
        '{{ forms.text_field("title", "Title", value=typed) }}{% endcall %}'
    ).render(typed=typed)

    [token, title] = with_tag(page, "input")
    assert token.attributes == {"type": "hidden", "name": "csrf_token", "value": "the-token"}
    assert title.attributes["value"] == typed
    assert "<b" not in page


def test_a_hidden_field_carries_its_value_and_what_a_script_reads_from_it() -> None:
    typed = "\"><b id='note'>&"
    page = environment.from_string(
        '{% import "macros/forms.html" as forms %}'
        '{{ forms.hidden_field("shown", typed, attributes={"id": "shown", "data-label": typed}) }}'
    ).render(typed=typed)

    [field] = elements(page)
    assert field.tag == "input"
    assert field.attributes == {
        "type": "hidden",
        "name": "shown",
        "value": typed,
        "id": "shown",
        "data-label": typed,
    }


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ('text_field("f", "F")', {"type": "text", "inputmode": None, "autocapitalize": None}),
        ('name_field("f", "F")', {"type": "text", "autocapitalize": "words"}),
        ('email_field("f", "F")', {"type": "text", "inputmode": "email", "autocapitalize": "none"}),
        ('phone_field("f", "F")', {"type": "tel", "inputmode": "tel"}),
        (
            'password_field("f", "F", "new-password")',
            {"type": "password", "autocomplete": "new-password", "autocapitalize": "none"},
        ),
    ],
)
def test_each_kind_brings_its_keyboard(call: str, expected: dict[str, str | None]) -> None:
    attributes = element(render(call), "f").attributes

    assert {name: attributes.get(name) for name in expected} == expected
    assert attributes["required"] == ""


def test_without_an_autocomplete_kind_the_browser_may_still_restore_what_was_typed() -> None:
    assert "autocomplete" not in element(render('text_field("f", "F")'), "f").attributes
    assert "autocomplete" not in element(render('long_text("f", "F")'), "f").attributes


@pytest.mark.parametrize(
    "call",
    [
        'text_field("f", "Name", ',
        'long_text("f", "Name", ',
        f'select("f", "Name", {PLACES}, "Choose", ',
    ],
)
def test_hint_and_error_stay_together_and_are_tied_to_the_field(call: str) -> None:
    page = render(call + 'hint="As on your resume.", errors=("Enter it.", "Shorter."))')

    attributes = element(page, "f").attributes
    assert attributes["aria-describedby"] == "f-hint f-error"
    assert attributes["aria-invalid"] == "true"
    assert [item.attributes["for"] for item in with_tag(page, "label")] == ["f"]
    for words in ("As on your resume.", "Enter it.", "Shorter."):
        assert words in page


def test_a_group_of_checkboxes_ties_its_words_to_the_group() -> None:
    page = render(
        f'checkboxes("m", "Where?", {PLACES}, selected=("india",), hint="Any.", errors=("One.",))'
    )

    [group] = with_tag(page, "fieldset")
    first, second = with_tag(page, "input")
    assert group.attributes["aria-describedby"] == "m-hint m-error"
    assert group.attributes["aria-labelledby"] == "m-legend"
    assert (first.attributes["id"], second.attributes["id"]) == ("m", "m-option-2")
    assert [box.attributes["aria-invalid"] for box in (first, second)] == ["true", "true"]
    assert "checked" not in first.attributes
    assert "checked" in second.attributes


def test_a_checkbox_of_its_own_is_labelled_and_ties_its_error_to_itself() -> None:
    page = render('checkbox("later", "Answer later", checked=true, errors=("Choose one.",))')
    plain = element(render('checkbox("later", "Answer later")'), "later").attributes

    box = element(page, "later").attributes
    assert (box["type"], box["name"], box["value"]) == ("checkbox", "later", "yes")
    assert (box["aria-invalid"], box["aria-describedby"]) == ("true", "later-error")
    assert "checked" in box
    assert element(page, "later-error")
    assert not {"checked", "required", "aria-invalid", "aria-describedby"} & set(plain)


def test_no_answer_can_take_an_id_that_the_group_uses_itself() -> None:
    answers = {name: name for name in ("m", "legend", "hint", "error", "reason", "option-2", "a b")}
    page = environment.from_string(
        '{% import "macros/forms.html" as forms %}'
        '{% call forms.form("save", "/save", "token") %}'
        '{{ forms.checkboxes("m", "Which?", answers, hint="Any.", errors=("One.",)) }}'
        "{% endcall %}"
    ).render(answers=answers)

    [_, *boxes] = with_tag(page, "input")
    assert [box.attributes["value"] for box in boxes] == list(answers)
    assert_ids_are_distinct(page)


def test_a_yes_or_no_question_is_one_group_with_nothing_chosen() -> None:
    page = render('yes_no("visa", "Do you need a visa?", errors=("Choose yes or no.",))')

    [group] = with_tag(page, "fieldset")
    choices = with_tag(page, "input")
    assert group.attributes["role"] == "radiogroup"
    assert group.attributes["aria-invalid"] == "true"
    assert [choice.attributes["value"] for choice in choices] == ["yes", "no"]
    assert all("required" in choice.attributes for choice in choices)
    assert not [choice for choice in choices if "checked" in choice.attributes]
    assert not [choice for choice in choices if "aria-invalid" in choice.attributes]


def test_only_what_may_be_left_empty_is_marked() -> None:
    needed = render('text_field("f", "Middle name")')
    optional = render('text_field("f", "Middle name", optional=true)')

    assert "optional" not in needed
    assert "(optional)" in optional
    assert "required" not in element(optional, "f").attributes


def test_a_field_that_cannot_be_filled_in_says_why() -> None:
    page = render('text_field("f", "Notice", disabled_reason="Add a resume first.")')

    assert "disabled" in element(page, "f").attributes
    assert element(page, "f").attributes["aria-describedby"] == "f-reason"
    assert "Add a resume first." in page


def test_a_long_text_keeps_its_first_line_break() -> None:
    assert ">\n\nSecond line</textarea>" in render(
        r'long_text("f", "Answer", value="\nSecond line")'
    )


def test_the_summary_counts_and_links_what_is_wrong() -> None:
    page = render(
        'error_summary({"a": ("One.", "Two."), "b": (), "c": ("Three.",)}, "Save", "Not saved.")'
    )

    summary = element(page, "error-summary").attributes
    assert "2 things to correct" in page
    assert [link.attributes["href"] for link in with_tag(page, "a")] == ["#a", "#c"]
    assert (summary["tabindex"], summary["role"]) == ("-1", "group")
    assert "autofocus" in summary
    assert "alert" not in page.replace("circle-alert", "")


@pytest.mark.parametrize(
    "markup",
    [
        '<input name="a">',
        '<input type="file">',
        "<SELECT>",
        "<textarea>",
        '<label for="a">',
        "<fieldset>",
        "<legend>",
    ],
)
def test_a_hand_written_field_is_recognised(markup: str) -> None:
    assert HAND_WRITTEN.search(markup)


def test_only_the_macros_write_fields() -> None:
    found = [
        path.name
        for path in TEMPLATES.rglob("*.html")
        if path.parent.name != "macros" and HAND_WRITTEN.search(path.read_text())
    ]

    assert found == []
