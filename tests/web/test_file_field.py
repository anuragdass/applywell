import re

import pytest
from jinja2 import TemplateRuntimeError, UndefinedError
from pydantic import ValidationError

from applywell.schemas.resumes import MEBIBYTE, ResumeLimits
from applywell.web.file_rules import RESUME_FILE, FileRules, shown_name
from applywell.web.templating import environment
from tests.web.markup import assert_a_file_can_be_sent, assert_ids_are_distinct, element, elements

SAVED = '{"name": "Asha resume.pdf", "date": "3 November 2026"}'
SENDS_A_FILE = '<form enctype="multipart/form-data"></form>'


def render(call: str, content: str = "", **values: object) -> str:
    source = '{% import "macros/forms.html" as forms %}'
    if content:
        source += "{% call forms." + call + " %}" + content + "{% endcall %}"
    else:
        source += "{{ forms." + call + " }}"
    return environment.from_string(source).render(rules=RESUME_FILE, **values)


@pytest.mark.parametrize(
    ("call", "message"),
    [
        ('file_field("resume", "", rules)', "needs a label"),
        ('file_field("resume", "Resume", none)', "the kinds it accepts and the largest size"),
        ('file_field("resume", "Resume", rules, disabled_reason=" ")', "needs a reason"),
        ('file_field("resume", "Resume", rules, saved={"name": "a.pdf", "date": ""})', "its date"),
        ('file_field("resume", "Resume", rules, sample={"view": "lost"})', "Unknown view"),
    ],
)
def test_a_file_field_that_would_leave_a_person_guessing_fails(call: str, message: str) -> None:
    with pytest.raises(TemplateRuntimeError, match=message):
        render(call)


@pytest.mark.parametrize(
    ("call", "missing"),
    [('file_field("resume", rules=rules)', "label"), ('file_field("resume", "Resume")', "rules")],
)
def test_a_forgotten_label_or_rule_fails(call: str, missing: str) -> None:
    with pytest.raises((UndefinedError, TemplateRuntimeError), match=missing):
        render(call)


@pytest.mark.parametrize(
    "wrong",
    [
        {"kinds": ""},
        {"accept": ()},
        {"accept": ("pdf",)},
        {"accept": (".pdf,.exe",)},
        {"accept": ("image/*",)},
        {"max_bytes": 0},
        {"max_bytes": MEBIBYTE + 1},
    ],
)
def test_rules_without_kinds_or_a_plain_limit_are_refused(wrong: dict[str, object]) -> None:
    rules = {"kinds": "PDF", "accept": (".pdf",), "max_bytes": MEBIBYTE}

    FileRules.model_validate(rules)
    with pytest.raises(ValidationError):
        FileRules.model_validate(rules | wrong)


def test_the_page_says_what_the_resume_reader_accepts() -> None:
    attributes = element(render('file_field("resume", "Resume", rules)'), "resume").attributes

    assert RESUME_FILE.max_bytes == ResumeLimits().max_bytes
    assert RESUME_FILE.hint == "PDF or Word (.docx), up to 10 MB."
    assert attributes["type"] == "file"
    assert (attributes["accept"] or "").startswith(".pdf,.docx,application/pdf,")
    assert attributes["data-max-bytes"] == str(10 * MEBIBYTE)
    assert "multiple" not in attributes
    assert "capture" not in attributes


def test_the_field_is_named_and_described() -> None:
    page = render('file_field("resume", "Resume", rules, hint="The newest.", errors=("Wrong.",))')

    attributes = element(page, "resume").attributes
    assert attributes["aria-labelledby"] == "resume-label resume-choose"
    assert attributes["aria-describedby"] == "resume-hint resume-error"
    assert attributes["aria-invalid"] == "true"
    assert "The newest. PDF or Word (.docx), up to 10 MB." in page
    assert_ids_are_distinct(page)


def test_only_a_file_that_is_still_missing_is_required() -> None:
    needed = element(render('file_field("f", "Resume", rules)'), "f")
    optional = element(render('file_field("f", "Resume", rules, optional=true)'), "f")
    saved = element(render(f'file_field("f", "Resume", rules, saved={SAVED})'), "f")

    assert "required" in needed.attributes
    assert "required" not in optional.attributes
    assert "required" not in saved.attributes
    assert saved.attributes["aria-describedby"] == "f-hint f-file"


def test_a_saved_file_shows_its_name_and_date_and_can_be_replaced() -> None:
    page = render(f'file_field("f", "Resume", rules, saved={SAVED})')

    for words in ("Asha resume.pdf", "Saved on 3 November 2026", ">Replace<"):
        assert words in page
    assert "(optional)" not in page


def test_a_refused_file_has_to_be_chosen_again() -> None:
    page = render(
        'file_field("f", "Resume", rules, errors=("Wrong.",), not_kept=name)',
        name="<b>x</b>\u202efdp.pdf",
    )

    assert "“&lt;b&gt;x&lt;/b&gt;fdp.pdf” was not kept. Choose a file again." in page
    assert "<b>" not in page
    assert "\u202e" not in page


def test_only_characters_that_change_how_a_name_reads_are_left_out() -> None:
    assert shown_name("a\u202eb\u2066c\u200fd\x00e\nf") == "abcdef"
    for name in ("Lebenslauf für Zoë.pdf", "سيرة ذاتية.pdf", "मेरा\u200dबायोडाटा.pdf"):
        assert shown_name(name) == name


def test_a_form_that_sends_a_file_has_one_token_and_works_without_javascript() -> None:
    page = render(
        'form("f", "/upload", "token", sends_file=true, attributes={"hx-target": "#content"})',
        '{{ forms.file_field("resume", "Resume", rules) }}',
    )

    form = element(page, "f").attributes
    assert (form["method"], form["action"], form["enctype"]) == (
        "post",
        "/upload",
        "multipart/form-data",
    )
    assert (form["hx-post"], form["hx-swap"]) == ("/upload", "outerHTML")
    assert form["hx-target"] == "#content"
    assert len(re.findall("hx-target", page)) == 1
    tokens = [item for item in elements(page) if item.attributes.get("name") == "csrf_token"]
    assert len(tokens) == 1


def test_a_form_that_would_drop_its_file_fails() -> None:
    with pytest.raises(TemplateRuntimeError, match="has to say that it sends one"):
        render('form("f", "/upload", "token")', '{{ forms.file_field("r", "Resume", rules) }}')


def test_a_plain_form_is_sent_as_before() -> None:
    form = element(render('form("f", "/save", "token")', "Fields"), "f")

    assert form.attributes == {"id": "f", "method": "post", "action": "/save"}


@pytest.mark.parametrize("scripts", [(), ("fields.js",), ("upload.js", "fields.js")])
def test_a_page_that_cannot_report_on_an_upload_is_noticed(scripts: tuple[str, ...]) -> None:
    page = SENDS_A_FILE + "".join(f'<script src="/static/js/{name}"></script>' for name in scripts)

    with pytest.raises(AssertionError, match=r"needs buttons\.js, fields\.js"):
        assert_a_file_can_be_sent(page)
