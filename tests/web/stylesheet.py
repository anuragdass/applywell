import re
from collections.abc import Mapping

REFERENCE = re.compile(r"var\(--([\w-]+)\)")
FUNCTION = re.compile(r"\b(?:calc|min|minmax|repeat|rotate)\(")
SEPARATOR = re.compile(r"[\s,/*)]+")
SELECTOR = re.compile(r"[^@{};]+(?: \{|,)")
DECLARATION = re.compile(r"([\w-]+): ([^{};]+);")
KEYFRAMES = re.compile(r"@keyframes [\w-]+ \{")
WIDTH_QUERY = re.compile(r"@media \(min-width: ([\d.]+rem)\) \{")

KEYWORDS = frozenset(
    [
        "+",
        "-",
        "absolute",
        "all",
        "antialiased",
        "anywhere",
        "auto",
        "auto-fill",
        "auto-fit",
        "background-color",
        "balance",
        "block",
        "border-box",
        "border-color",
        "break-word",
        "center",
        "color",
        "column",
        "dark",
        "flex",
        "flex-start",
        "grid",
        "hidden",
        "infinite",
        "inline-flex",
        "inline-grid",
        "inline-size",
        "light",
        "linear",
        "none",
        "nowrap",
        "pointer",
        "pretty",
        "progress",
        "solid",
        "space-between",
        "spin",
        "sticky",
        "stretch",
        "tabular-nums",
        "translate",
        "transparent",
        "visible",
        "wrap",
    ]
)
LITERALS: Mapping[str, frozenset[str]] = {
    "border-bottom": frozenset({"0"}),
    "display": frozenset({"!important"}),
    "flex": frozenset({"1"}),
    "grid-area": frozenset({"1"}),
    "grid-template-columns": frozenset({"0", "1fr", "100%"}),
    "height": frozenset({"100%", "100dvh"}),
    "margin": frozenset({"0"}),
    "margin-inline": frozenset({"-1"}),
    "margin-top": frozenset({"0"}),
    "min-height": frozenset({"100dvh"}),
    "min-width": frozenset({"0"}),
    "order": frozenset({"0", "1"}),
    "padding": frozenset({"0"}),
    "top": frozenset({"0"}),
    "transform": frozenset({"1turn"}),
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
            shape.fullmatch(line) for shape in (SELECTOR, KEYFRAMES)
        ):
            violations.append(line)
    return violations
