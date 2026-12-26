import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import quote

LINK_SCHEMES = frozenset({"http", "https", "mailto", "tel"})
LINKS_HEADING = "Links:"
_PUNCTUATION_AROUND_A_LINK = ".,;:()[]{}<>|\"'•"
_REPLACEMENTS = str.maketrans(
    {
        "\r": "\n",
        "\x0b": "\n",
        "\x0c": "\n",
        "\u2028": "\n",
        "\u2029": "\n",
        "\ufeff": "",
        # Bullets from WinAnsi and Symbol fonts that arrive without a Unicode mapping.
        "\x7f": "•",
        "\uf0a7": "•",
        "\uf0b7": "•",
    }
)
_PRESENTATION_LIGATURES = re.compile("[\ufb00-\ufb06]")
_EXTRA_BLANK_LINES = re.compile(r"\n{3,}")
# Stands for a tab or a wide gap within a line: two cells or columns, not two words.
GAP = "\t"
_GAP_AFTER_A_BULLET = re.compile(rf"^([\u2022\u2023\u2043\u2219\u25aa\u25cf\u25e6\u2013*-]){GAP}")
_PATH_START = re.compile(r"(?=[/?#])")


def clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").translate(_REPLACEMENTS)
    text = "".join(
        character
        for character in text
        if character in "\n\t" or unicodedata.category(character) not in {"Cc", "Cs"}
    )
    text = _PRESENTATION_LIGATURES.sub(
        lambda match: unicodedata.normalize("NFKC", match.group()), text
    )
    lines = (_clean_line(line) for line in unicodedata.normalize("NFC", text).split("\n"))
    return _EXTRA_BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()


def _clean_line(line: str) -> str:
    cells = (" ".join(cell.split()) for cell in line.split(GAP))
    return _GAP_AFTER_A_BULLET.sub(r"\1 ", GAP.join(filter(None, cells)))


def comparable_link(address: str) -> str:
    """Reduces an address by only what cannot change where it leads."""
    scheme, separator, rest = address.partition(":")
    if separator and scheme.lower() in LINK_SCHEMES:
        address = rest
    if scheme.lower() == "mailto":
        address = address.partition("?")[0]
    address = address.removeprefix("//")
    host, *path = _PATH_START.split(address, maxsplit=1)
    return host.casefold().removeprefix("www.") + "".join(path).removesuffix("/")


def _encode_unprintable(link: str) -> str:
    return "".join(
        quote(character) if character.isspace() or not character.isprintable() else character
        for character in link
    )


def with_links(body: str, links: Iterable[str]) -> str:
    seen = {comparable_link(word.strip(_PUNCTUATION_AROUND_A_LINK)) for word in body.split()}
    hidden: list[str] = []
    for link in (_encode_unprintable(link.strip()) for link in links):
        scheme, separator, _ = link.partition(":")
        if not separator or scheme.lower() not in LINK_SCHEMES or comparable_link(link) in seen:
            continue
        seen.add(comparable_link(link))
        hidden.append(link)
    if not hidden:
        return body
    return "\n".join([body, "", LINKS_HEADING, *hidden])
