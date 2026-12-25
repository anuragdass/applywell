import re
from dataclasses import dataclass

from applywell.web.templating import STATIC_DIRECTORY

STYLESHEET = STATIC_DIRECTORY / "css" / "app.css"
READABLE_TEXT = 4.5
VISIBLE_EDGE = 3
LINEAR_CHANNEL_LIMIT = 0.04045

TOKEN_BLOCK = re.compile(r"^:root \{\n(.*?)^\}", re.DOTALL | re.MULTILINE)
DECLARATION = re.compile(r"--([\w-]+):\s*([^;]+);")
HEX_COLOUR = re.compile(r"#[0-9a-f]{6}")


@dataclass(frozen=True)
class Colour:
    light: str
    dark: str


@dataclass(frozen=True)
class Contrast:
    light: float
    dark: float


@dataclass(frozen=True)
class Ground:
    token: str
    name: str
    inks: tuple[str, ...]
    edges: tuple[str, ...] = ()


STATUS_INKS = ("success", "warning", "danger")
NEUTRAL_INKS = ("text", "text-muted", "text-subtle", "accent-text", "visited", *STATUS_INKS)
NEUTRAL_EDGES = ("border-strong", "accent-text")

GROUNDS = (
    Ground("canvas", "Page", NEUTRAL_INKS, NEUTRAL_EDGES),
    Ground("surface", "Panel", NEUTRAL_INKS, NEUTRAL_EDGES),
    Ground("raised", "Raised panel", NEUTRAL_INKS, NEUTRAL_EDGES),
    Ground("fill", "Quiet fill", NEUTRAL_INKS, NEUTRAL_EDGES),
    Ground("fill-hover", "Quiet fill, hover", NEUTRAL_INKS, NEUTRAL_EDGES),
    Ground("fill-pressed", "Quiet fill, pressed", ("text",)),
    Ground("accent", "Cobalt, work in progress", ("on-accent", "on-accent-muted")),
    Ground("accent-hover", "Cobalt, hover", ("on-accent",)),
    Ground("accent-pressed", "Cobalt, pressed", ("on-accent",)),
    Ground("accent-deep", "Second button on cobalt", ("on-accent",)),
    Ground("accent-deep-hover", "Second button on cobalt, hover", ("on-accent",)),
    Ground("accent-deep-pressed", "Second button on cobalt, pressed", ("on-accent",)),
    Ground("on-accent", "Main button on cobalt", ("accent-pressed",)),
    Ground("on-accent-hover", "Main button on cobalt, hover", ("accent-pressed",)),
    Ground("on-accent-muted", "Main button on cobalt, pressed", ("accent-pressed",)),
    Ground("accent-subtle", "Cobalt, subtle", ("text", "text-muted", "accent-text")),
    Ground(
        "attention",
        "Yellow, needs you",
        ("on-attention", "on-attention-muted", "on-attention-danger"),
    ),
    Ground("attention-hover", "Yellow, hover", ("on-attention",)),
    Ground("attention-pressed", "Yellow, pressed", ("on-attention",)),
    Ground(
        "attention-control",
        "Second button or field on yellow",
        ("on-attention", "on-attention-muted", "on-attention-danger"),
    ),
    Ground("attention-control-hover", "Second button on yellow, hover", ("on-attention",)),
    Ground("attention-control-pressed", "Second button on yellow, pressed", ("on-attention",)),
    Ground("on-attention", "Main button on yellow", ("attention-control",)),
    Ground("on-attention-hover", "Main button on yellow, hover", ("attention-control",)),
    Ground("on-attention-muted", "Main button on yellow, pressed", ("attention-control",)),
    Ground("attention-subtle", "Yellow, subtle", ("text", "text-muted", "attention-text")),
    Ground("success-subtle", "Success, subtle", ("text", "text-muted", "success")),
    Ground("warning-subtle", "Warning, subtle", ("text", "text-muted", "warning")),
    Ground("danger-subtle", "Danger, subtle", ("text", "text-muted", "danger")),
    Ground("danger-solid", "Confirms deleting", ("on-danger",)),
    Ground("danger-solid-hover", "Confirms deleting, hover", ("on-danger",)),
    Ground("danger-solid-pressed", "Confirms deleting, pressed", ("on-danger",)),
    Ground("company-clay", "Company initial, clay", ("on-company-clay",)),
    Ground("company-moss", "Company initial, moss", ("on-company-moss",)),
    Ground("company-plum", "Company initial, plum", ("on-company-plum",)),
    Ground("company-lagoon", "Company initial, lagoon", ("on-company-lagoon",)),
    Ground("company-sand", "Company initial, sand", ("on-company-sand",)),
)


def read_tokens() -> dict[str, str]:
    block = TOKEN_BLOCK.search(STYLESHEET.read_text())
    if block is None:
        raise ValueError(f"{STYLESHEET.name} defines no design tokens")
    return dict(DECLARATION.findall(block.group(1)))


def read_colours() -> dict[str, Colour]:
    return {
        name.removeprefix("color-"): Colour(light=shades[0], dark=shades[-1])
        for name, value in read_tokens().items()
        if name.startswith("color-") and (shades := HEX_COLOUR.findall(value))
    }


def luminance(colour: str) -> float:
    channels = (int(colour[start : start + 2], 16) / 255 for start in (1, 3, 5))
    red, green, blue = (
        channel / 12.92 if channel <= LINEAR_CHANNEL_LIMIT else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(first: str, second: str) -> float:
    darker, lighter = sorted((luminance(first), luminance(second)))
    return (lighter + 0.05) / (darker + 0.05)


def measure_contrast(colours: dict[str, Colour]) -> dict[tuple[str, str], Contrast]:
    return {
        (ground.token, token): Contrast(
            light=contrast_ratio(colours[ground.token].light, colours[token].light),
            dark=contrast_ratio(colours[ground.token].dark, colours[token].dark),
        )
        for ground in GROUNDS
        for token in (*ground.inks, *ground.edges)
    }
