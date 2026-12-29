import re
from collections.abc import Mapping

REFERENCE = re.compile(r"var\(--([\w-]+)\)")
FUNCTION = re.compile(r"\b(?:calc|inset|min|minmax|repeat|rotate)\(")
SEPARATOR = re.compile(r"[\s,/*)]+")
SELECTOR = re.compile(r"[^@{};]+(?: \{|,)")
DECLARATION = re.compile(r"([\w-]+): ([^{};]+);")
KEYFRAMES = re.compile(r"@keyframes [\w-]+ \{")
WIDTH_QUERY = re.compile(r"@media \(min-width: ([\d.]+rem)\) \{")
FEATURE_QUERY = re.compile(r"@media \((?:hover: none|forced-colors: active)\) \{")

KEYWORDS = frozenset(
    [
        "+",
        "-",
        "-webkit-box",
        "Canvas",
        "GrayText",
        "CanvasText",
        "absolute",
        "all",
        "antialiased",
        "anywhere",
        "auto",
        "auto-fill",
        "auto-fit",
        "background-color",
        "balance",
        "baseline",
        "block",
        "border-box",
        "border-color",
        "both",
        "break-word",
        "center",
        "color",
        "column",
        "dark",
        "dashed",
        "disc",
        "ellipsis",
        "end",
        "fixed",
        "fit-content",
        "flex",
        "flex-end",
        "flex-start",
        "grid",
        "hidden",
        "infinite",
        "inherit",
        "initial",
        "inline-block",
        "inline-flex",
        "inline-grid",
        "inline-size",
        "inline-start",
        "light",
        "line-through",
        "linear",
        "manipulation",
        "middle",
        "none",
        "normal",
        "not-allowed",
        "nowrap",
        "pointer",
        "pre-wrap",
        "pretty",
        "progress",
        "relative",
        "row",
        "solid",
        "span",
        "space-between",
        "spin",
        "start",
        "static",
        "sticky",
        "stretch",
        "tabular-nums",
        "translate",
        "transparent",
        "underline",
        "vertical",
        "visible",
        "wrap",
    ]
)
LITERALS: Mapping[str, frozenset[str]] = {
    "border-bottom": frozenset({"0"}),
    "border-radius": frozenset({"0"}),
    "clip-path": frozenset({"50%"}),
    "display": frozenset({"!important"}),
    "flex": frozenset({"1", "100%", "999"}),
    "grid-area": frozenset({"1"}),
    "grid-column": frozenset({"1", "2", "3"}),
    "grid-row": frozenset({"1", "2", "3"}),
    "grid-template-columns": frozenset({"0", "1fr", "2fr", "3fr", "100%"}),
    "grid-template-rows": frozenset({"0", "1fr"}),
    "height": frozenset({"100%", "100dvh"}),
    "inset": frozenset({"0"}),
    "margin": frozenset({"0", "-1"}),
    "margin-block": frozenset({"-1"}),
    "margin-bottom": frozenset({"0"}),
    "margin-inline": frozenset({"-1"}),
    "margin-top": frozenset({"0", "-1"}),
    "max-width": frozenset({"100%"}),
    "min-height": frozenset({"100dvh"}),
    "min-width": frozenset({"0", "100%"}),
    "opacity": frozenset({"0", "1"}),
    "order": frozenset({"0", "1"}),
    "outline-offset": frozenset({"0", "-1"}),
    "padding": frozenset({"0"}),
    "padding-inline": frozenset({"0"}),
    "scroll-padding-bottom": frozenset({"0"}),
    "top": frozenset({"0"}),
    "transform": frozenset({"0.5turn", "1turn"}),
    "touch-action": frozenset({"pinch-zoom"}),
    "translate": frozenset({"0", "-100%", "100%", "100cqi"}),
    "width": frozenset({"100%"}),
}


def unknown_parts(name: str, value: str, tokens: set[str]) -> list[str]:
    undefined = [token for token in REFERENCE.findall(value) if token not in tokens]
    rest = FUNCTION.sub(" ", REFERENCE.sub(" ", value))
    allowed = KEYWORDS | LITERALS.get(name, frozenset())
    literals = [part for part in SEPARATOR.split(rest) if part and part not in allowed]
    return undefined + literals


def find_violations(rules: str, tokens: Mapping[str, str]) -> list[str]:
    breakpoints = {value for name, value in tokens.items() if name.startswith("breakpoint-")}
    local = {name.removeprefix("--") for name, _ in DECLARATION.findall(rules) if name[:2] == "--"}
    violations: list[str] = []
    for line in map(str.strip, rules.splitlines()):
        if declaration := DECLARATION.fullmatch(line):
            if unknown_parts(declaration[1], declaration[2], {*tokens, *local}):
                violations.append(line)
        elif query := WIDTH_QUERY.fullmatch(line):
            if query[1] not in breakpoints:
                violations.append(line)
        elif line not in ("", "}") and not any(
            shape.fullmatch(line) for shape in (SELECTOR, KEYFRAMES, FEATURE_QUERY)
        ):
            violations.append(line)
    return violations
