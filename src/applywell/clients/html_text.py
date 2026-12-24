import html
from html.parser import HTMLParser

_HIDDEN_TAGS = frozenset({"script", "style", "template"})
_LIST_TAGS = frozenset({"ul", "ol"})
_CELL_TAGS = frozenset({"td", "th"})
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "div",
        "dl",
        "dt",
        "dd",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "main",
        "nav",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        *_LIST_TAGS,
    }
)


class UnreadableMarkupError(ValueError):
    pass


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._pieces: list[str] = []
        self._hidden_depth = 0
        self._breaks = 0
        self._space = False
        self._bullet = False
        self._list_depth = 0

    @property
    def text(self) -> str:
        return "".join(self._pieces)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _HIDDEN_TAGS:
            self._hidden_depth += 1
        elif tag == "br":
            self._breaks = min(self._breaks + 1, 2)
        elif tag == "li":
            self._break_line(1)
            self._bullet = True
        elif tag in _CELL_TAGS:
            self._space = True
        elif tag in _BLOCK_TAGS:
            self._break_block()
            if tag in _LIST_TAGS:
                self._list_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _HIDDEN_TAGS:
            self._hidden_depth = max(self._hidden_depth - 1, 0)
        elif tag == "li":
            self._break_line(1)
            self._bullet = False
        elif tag in _BLOCK_TAGS:
            if tag in _LIST_TAGS:
                self._list_depth = max(self._list_depth - 1, 0)
            self._break_block()

    def handle_data(self, data: str) -> None:
        if self._hidden_depth:
            return
        words = data.split()
        if not words:
            self._space = self._space or bool(data)
            return
        if self._pieces and self._breaks:
            self._pieces.append("\n" * self._breaks)
        elif self._pieces and (self._space or data[0].isspace()):
            self._pieces.append(" ")
        if self._bullet:
            self._pieces.append("- ")
        self._pieces.append(" ".join(words))
        self._breaks = 0
        self._bullet = False
        self._space = data[-1].isspace()

    def _break_block(self) -> None:
        self._break_line(1 if self._list_depth else 2)

    def _break_line(self, count: int) -> None:
        self._breaks = max(self._breaks, count)


def html_to_text(markup: str, *, entity_escaped: bool = False) -> str:
    extractor = _TextExtractor()
    try:
        extractor.feed(html.unescape(markup) if entity_escaped else markup)
        extractor.close()
    except ValueError as error:
        raise UnreadableMarkupError("the markup holds an unreadable character reference") from error
    return extractor.text
