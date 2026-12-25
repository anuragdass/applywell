import re
from pathlib import Path

import pytest

from applywell.web.design_tokens import (
    GROUNDS,
    READABLE_TEXT,
    STYLESHEET,
    TOKEN_BLOCK,
    VISIBLE_EDGE,
    Ground,
    contrast_ratio,
    measure_contrast,
    read_colours,
    read_tokens,
)
from tests.web.stylesheet import find_violations

OTHER_STYLESHEETS = [path for path in STYLESHEET.parent.glob("*.css") if path != STYLESHEET]
FONT_FACE = re.compile(r"^@font-face \{\n(.*?)^\}\n", re.DOTALL | re.MULTILINE)
REDUCED_MOTION = re.compile(
    r"^@media \(prefers-reduced-motion: reduce\) \{\n"
    r"  :root \{\n(?:    --duration-[\w-]+: 0ms;\n)+  \}\n\}\n",
    re.MULTILINE,
)
FACE_DETAIL = re.compile(r"([\w-]+): ([^;]+);")
FONT_ASCENT = 97
FONT_DESCENT = 25


def rules_after_the_definitions(stylesheet: str) -> str:
    rules, blocks = TOKEN_BLOCK.subn("", FONT_FACE.sub("", stylesheet), count=1)
    assert blocks == 1
    return REDUCED_MOTION.sub("", rules, count=1)


@pytest.mark.parametrize("ground", GROUNDS, ids=lambda ground: ground.token)
def test_text_and_edges_stand_out_in_light_and_dark(ground: Ground) -> None:
    contrast = measure_contrast(read_colours())

    for tokens, minimum in ((ground.inks, READABLE_TEXT), (ground.edges, VISIBLE_EDGE)):
        for token in tokens:
            measured = contrast[(ground.token, token)]
            assert min(measured.light, measured.dark) >= minimum, token


def test_every_colour_is_measured() -> None:
    measured = {token for ground in GROUNDS for token in (ground.token, *ground.inks)}
    unmeasured = read_colours().keys() - measured

    assert unmeasured == {"border", "border-strong"}


@pytest.mark.parametrize(
    ("first", "second", "ratio"),
    [("#000000", "#ffffff", 21), ("#ffffff", "#ffffff", 1), ("#767676", "#ffffff", 4.54)],
)
def test_contrast_follows_the_wcag_formula(first: str, second: str, ratio: float) -> None:
    assert contrast_ratio(first, second) == pytest.approx(ratio, abs=0.01)
    assert contrast_ratio(second, first) == pytest.approx(ratio, abs=0.01)


def test_the_app_styles_take_every_value_from_a_token() -> None:
    rules = rules_after_the_definitions(STYLESHEET.read_text())

    assert find_violations(rules, read_tokens()) == []


@pytest.mark.parametrize("path", OTHER_STYLESHEETS, ids=lambda path: path.name)
def test_other_styles_take_every_value_from_a_token(path: Path) -> None:
    assert find_violations(path.read_text(), read_tokens()) == []


@pytest.mark.parametrize(
    "line",
    [
        "background: white;",
        "background: #FFFFFF;",
        "background: rgb(255 255 255);",
        "border-radius: 50%;",
        "z-index: 40;",
        "z-index: 1;",
        "font-weight: 500;",
        "font-weight: bold;",
        "line-height: 1.3;",
        "line-height: 1;",
        "opacity: 0.5;",
        "max-width: 60vw;",
        "min-height: calc(var(--space-9) * 1.5);",
        "padding: var(--space-88);",
        "padding: var(--space-88, 0);",
        "padding: var(--space-4, 0);",
        "--tone: 40;",
        "color: var(--color-text); background: white;",
        "@media (min-width: 60rem) {",
        "@media (min-width: 48rem) and (max-width: 60rem) {",
        ".panel { background: white; }",
        "/* color: white; */",
    ],
)
def test_a_value_outside_the_tokens_is_found(line: str) -> None:
    rules = f".panel {{\n  color: var(--color-text);\n  {line}\n}}\n"

    assert find_violations(rules, read_tokens()) == [line]


def test_the_fallback_fonts_are_fitted_to_the_product_font() -> None:
    faces = [dict(FACE_DETAIL.findall(face)) for face in FONT_FACE.findall(STYLESHEET.read_text())]
    fallbacks = [face for face in faces if "size-adjust" in face]
    families = {face["font-family"] for face in fallbacks}

    assert sorted((face["font-family"], face["font-weight"]) for face in fallbacks) == [
        ('"Instrument Sans Arial"', "400 500"),
        ('"Instrument Sans Arial"', "600 700"),
        ('"Instrument Sans Roboto"', "400 500"),
        ('"Instrument Sans Roboto"', "600 700"),
    ]
    assert families <= set(read_tokens()["font-sans"].split(", "))
    for face in fallbacks:
        scale = percentage(face["size-adjust"]) / 100
        assert percentage(face["ascent-override"]) * scale == pytest.approx(FONT_ASCENT, abs=0.1)
        assert percentage(face["descent-override"]) * scale == pytest.approx(FONT_DESCENT, abs=0.1)
        assert percentage(face["line-gap-override"]) == 0


def percentage(value: str) -> float:
    return float(value.removesuffix("%"))
