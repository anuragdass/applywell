import re

import pytest
from jinja2 import TemplateRuntimeError, UndefinedError

from applywell.web.templating import WEB_DIRECTORY, environment
from tests.web.markup import (
    Element,
    assert_a_missing_answer_can_be_shown,
    assert_forms_can_be_told_apart,
    elements,
)

TEMPLATES = WEB_DIRECTORY / "templates"
HAND_WRITTEN = re.compile(
    r"""<(?:a|button)\b
    |<input\b[^>]*\btype=["']?(?:submit|button|image|reset)\b
    |role=["']?(?:button|link)\b
    |class=["'][^"']*(?<![\w-])(?:button|link)(?![\w-])""",
    re.VERBOSE,
)

SWAPPED_BESIDE = re.compile(r"<[^>]*\bhx-swap-oob\b[^>]*>")
SYNCED = re.compile(r"<(?!form\b)\w+\b[^>]*\bhx-sync=[^>]*")


def render(call: str) -> str:
    source = '{% import "macros/ui.html" as ui %}{{ ui.' + call + " }}"
    return environment.from_string(source).render()


def rendered(call: str) -> tuple[Element, ...]:
    return elements(render(call))


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ('button("", icon_name="x", icon_only=true)', "needs a label"),
        ('button("  ", icon_name="x", icon_only=true)', "needs a label"),
        ('button(none, icon_name="x", icon_only=true)', "needs a label"),
        ('button("Close", icon_only=true)', "needs an icon"),
        ('button("Save", variant="danger")', "Unknown button variant"),
        ('button("Save")', "submits needs a busy label"),
        ('button("Save", type="button", busy=true)', "needs a busy label"),
        ('button("Copy", type="button", done=true)', "needs a done label"),
        ('button("Save", disabled_reason="Add a resume first.")', "needs a reason, and an id"),
        (
            'button("Save", type="button", disabled_reason="", id="save")',
            "needs a reason, and an id",
        ),
        ('button("Jobs", href="/", busy_label="Opening")', "A link has no busy"),
        ('button("Jobs", href="/", disabled_reason="Not yet.", id="jobs")', "A link has no busy"),
        ('link("", "/")', "needs words"),
    ],
)
def test_a_button_that_would_leave_a_person_guessing_fails(call: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        render(call)


@pytest.mark.parametrize("call", ['button(icon_name="x", icon_only=true)', 'link(href="/")'])
def test_a_forgotten_label_fails(call: str) -> None:
    with pytest.raises(UndefinedError, match="label"):
        render(call)


def test_an_icon_only_button_keeps_its_name_for_screen_readers() -> None:
    page = render('button("Close", icon_name="x", icon_only=true, type="button")')

    assert '<span class="visually-hidden">Close</span>' in page


def test_a_button_submits_unless_told_otherwise() -> None:
    assert rendered('button("Save", busy_label="Saving")')[0].attributes["type"] == "submit"
    assert rendered('button("Close", type="button")')[0].attributes["type"] == "button"


def test_a_button_that_goes_somewhere_is_a_link() -> None:
    link = rendered('button("Sign in", href="/login")')[0]

    assert link.tag == "a"
    assert link.attributes == {"class": "button button--primary", "href": "/login"}


def test_an_unavailable_button_says_why_and_never_submits() -> None:
    page = rendered('button("Apply", disabled_reason="Add a resume first.", id="apply")')

    [blocker, button] = [item for item in page if item.tag == "button"]
    [reason] = [item for item in page if item.attributes.get("id") == "apply-reason"]
    assert blocker.attributes == {"type": "submit", "disabled": None, "hidden": None}
    assert button.attributes["type"] == "button"
    assert button.attributes["aria-disabled"] == "true"
    assert button.attributes["aria-describedby"] == "apply-reason"
    assert "disabled" not in button.attributes
    assert reason.tag == "p"


def test_labels_and_attributes_are_escaped() -> None:
    page = render(
        """button("<b>Copy</b>", type="button", attributes={"data-copy": '"><script>'})"""
    )

    assert "<b>" not in page
    assert "<script>" not in page


@pytest.mark.parametrize(
    "markup",
    [
        '<a href="/">Home</a>',
        "<button>Save</button>",
        '<input type="submit" value="Save">',
        "<input type=submit>",
        '<span role="button" tabindex="0">Save</span>',
        '<span class="wide button button--primary">Save</span>',
        "<span class='link'>Jobs</span>",
    ],
)
def test_a_hand_written_button_or_link_is_recognised(markup: str) -> None:
    assert HAND_WRITTEN.search(markup)


def test_only_the_macros_write_buttons_and_links() -> None:
    found = [
        path.name
        for path in TEMPLATES.rglob("*.html")
        if path.parent.name != "macros" and HAND_WRITTEN.search(path.read_text())
    ]

    assert found == []


@pytest.mark.parametrize(
    ("forms", "problem"),
    [
        ('<form action="/apply"></form>', "has no id"),
        ('<form id="apply"></form><form id="apply"></form>', "share an id"),
    ],
)
def test_forms_that_cannot_be_told_apart_are_noticed(forms: str, problem: str) -> None:
    with pytest.raises(AssertionError, match=problem):
        assert_forms_can_be_told_apart(forms)


def test_a_form_that_changes_something_comes_from_its_macro() -> None:
    written = [
        form
        for path in TEMPLATES.rglob("*.html")
        if path.parent.name != "macros"
        for form in re.findall(r"<form\b[^>]*", path.read_text())
    ]

    assert [form for form in written if ' id="' not in form or "post" in form] == []


@pytest.mark.parametrize(
    "body",
    [
        '<div id="notices"></div>',
        '<template id="no-answer"></template><template id="no-next-page"></template>',
        '<div id="notices"></div><template id="no-next-page"></template>',
        '<div id="notices"></div><template id="no-answer"></template>',
        '<div id="notices"></div><div id="notices"></div>'
        '<template id="no-answer"></template><template id="no-next-page"></template>',
    ],
)
def test_a_page_with_htmx_that_cannot_show_a_missing_answer_is_noticed(body: str) -> None:
    with pytest.raises(AssertionError, match="needs one"):
        assert_a_missing_answer_can_be_shown(f'<script src="/static/vendor/htmx-2.js">{body}')


def swaps_the_messages_from_outside(markup: str) -> bool:
    return any("notices" in tag for tag in SWAPPED_BESIDE.findall(markup))


@pytest.mark.parametrize(
    ("markup", "swapped"),
    [
        ('<div id="notices" hx-swap-oob="innerHTML"></div>', True),
        ('<div\n  hx-swap-oob="innerHTML:#notices"></div>', True),
        ('<div id="notices" role="alert"></div>', False),
        ('<div id="check-news" hx-swap-oob="innerHTML"></div>', False),
    ],
)
def test_an_answer_that_swaps_the_messages_is_recognised(markup: str, swapped: bool) -> None:
    assert swaps_the_messages_from_outside(markup) is swapped


def test_no_answer_takes_a_message_away_by_itself() -> None:
    # A refresh is answered with the same parts as a press, and only a press may clear.
    found = [
        path.name
        for path in TEMPLATES.rglob("*.html")
        if swaps_the_messages_from_outside(path.read_text())
    ]

    assert found == []


def lets_forms_inherit_its_sync(markup: str) -> bool:
    return any('hx-disinherit="hx-sync"' not in tag for tag in SYNCED.findall(markup))


@pytest.mark.parametrize(
    ("markup", "inherited"),
    [
        ('<section\n  hx-sync="this:replace">', True),
        ('<section hx-sync="this:replace" hx-disinherit="hx-sync">', False),
        ('<form hx-sync="this:drop">', False),
    ],
)
def test_an_area_that_hands_its_sync_to_its_forms_is_recognised(
    markup: str, inherited: bool
) -> None:
    assert lets_forms_inherit_its_sync(markup) is inherited


def test_no_live_area_cancels_the_requests_of_its_forms() -> None:
    markup = {path.name: path.read_text() for path in TEMPLATES.rglob("*.html")}

    assert SYNCED.search(markup["overview.html"])
    assert [name for name in markup if lets_forms_inherit_its_sync(markup[name])] == []
