import pytest

from applywell.clients.html_text import UnreadableMarkupError, html_to_text


def test_paragraphs_lists_and_line_breaks_are_kept() -> None:
    markup = (
        "<h2>About  the\n role</h2><p>Build <strong>useful</strong> things.<br>Daily.</p>"
        "<ul>\n  <li><p>Write code</p></li>\n  <li>Review it</li>\n</ul><p>Apply now</p>"
    )

    assert html_to_text(markup) == (
        "About the role\n\nBuild useful things.\nDaily.\n\n- Write code\n- Review it\n\nApply now"
    )


def test_scripts_styles_and_templates_are_dropped() -> None:
    markup = (
        "<style>p{color:red}</style><p>Kept</p><script>alert('<p>no</p>')</script>"
        "<template><template></template><p>hidden</p></template><p>Also</p>"
    )

    assert html_to_text(markup) == "Kept\n\nAlso"


@pytest.mark.parametrize(
    ("markup", "text"),
    [
        ("", ""),
        ("<p> </p><ul><li></li></ul>", ""),
        ("Fish&nbsp;&amp;&nbsp;chips", "Fish & chips"),
        ("a <b>b</b> <i>c</i>d", "a b cd"),
        ("<p>Zürich, 東京, नमस्ते</p>", "Zürich, 東京, नमस्ते"),
        ("<table><tr><td>Level</td><td>Senior</td></tr></table>", "Level Senior"),
        ("<ul><li></li></ul><p>After</p>", "After"),
        ("<p>Open<ul><li>one<li>two", "Open\n\n- one\n- two"),
        ("<p>Before</p><script>never closed", "Before"),
    ],
)
def test_edge_markup_reads_as_plain_text(markup: str, text: str) -> None:
    assert html_to_text(markup) == text


def test_nested_lists_stay_together() -> None:
    markup = "<p>Do</p><ul><li>a<ul><li>b</li><li>c</li></ul></li><li>d</li></ul><p>End</p>"

    assert html_to_text(markup) == "Do\n\n- a\n- b\n- c\n- d\n\nEnd"


@pytest.mark.parametrize(
    ("markup", "entity_escaped"),
    [
        ("&#" + "1" * 5000 + ";", False),
        ('<a title="&#' + "1" * 5000 + ';">x</a>', False),
        ("&amp;#" + "1" * 5000 + ";", True),
        ("&#" + "1" * 5000 + ";", True),
    ],
)
def test_an_unreadable_character_reference_is_refused(markup: str, entity_escaped: bool) -> None:
    with pytest.raises(UnreadableMarkupError):
        html_to_text(markup, entity_escaped=entity_escaped)
