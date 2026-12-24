from collections.abc import Iterator
from xml.etree.ElementTree import Element

from applywell.services.resume_text.elements import attribute, local_name

BULLET = "• "
_NOT_SHOWN = frozenset({"del", "moveFrom"})
_CHARACTERS = {"tab": "\t", "ptab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}


class WordBody:
    def __init__(self, list_styles: frozenset[str]) -> None:
        self._list_styles = list_styles

    def lines(self, element: Element) -> Iterator[str]:
        match local_name(element):
            case "p":
                yield from self._paragraph(element)
            case "tbl":
                yield from self._table(element)
            case _:
                for child in _shown_children(element):
                    yield from self.lines(child)

    def _paragraph(self, paragraph: Element) -> Iterator[str]:
        fragments: list[str] = []
        text_boxes: list[str] = []
        self._inline(paragraph, fragments, text_boxes)
        text = "".join(fragments)
        if text.strip():
            yield BULLET + text if self._is_list_item(paragraph) else text
        yield from text_boxes

    def _inline(self, element: Element, fragments: list[str], text_boxes: list[str]) -> None:
        for child in _shown_children(element):
            name = local_name(child)
            if name == "txbxContent":
                text_boxes.extend(self.lines(child))
            elif name == "t":
                fragments.append(child.text or "")
            elif name in _CHARACTERS:
                fragments.append(_CHARACTERS[name])
            else:
                self._inline(child, fragments, text_boxes)

    def _table(self, table: Element) -> Iterator[str]:
        for row in _nearest(table, "tr"):
            cells = ["\n".join(self.lines(cell)) for cell in _nearest(row, "tc")]
            filled = [cell for cell in cells if cell]
            if any("\n" in cell for cell in filled):
                yield from filled
            elif filled:
                yield " | ".join(filled)

    def _is_list_item(self, paragraph: Element) -> bool:
        number = _numbering_id(paragraph)
        if number is not None:
            return number != "0"
        return _value_at(paragraph, "pPr", "pStyle") in self._list_styles


def list_style_ids(styles: Element) -> frozenset[str]:
    numbering: dict[str, str | None] = {}
    parents: dict[str, str | None] = {}
    for style in styles:
        if local_name(style) != "style" or (identifier := attribute(style, "styleId")) is None:
            continue
        numbering[identifier] = _numbering_id(style)
        parents[identifier] = _value_at(style, "basedOn")

    resolved: dict[str, str | None] = {}

    def inherited(identifier: str | None) -> str | None:
        chain: dict[str, None] = {}
        number = None
        while identifier is not None and identifier not in chain:
            if identifier in resolved:
                number = resolved[identifier]
                break
            chain[identifier] = None
            if (number := numbering.get(identifier)) is not None:
                break
            identifier = parents.get(identifier)
        resolved.update(dict.fromkeys(chain, number))
        return number

    return frozenset(item for item in numbering if inherited(item) not in (None, "0"))


def _value_at(element: Element, *path: str) -> str | None:
    # An exact path, so that the superseded properties kept by tracked changes are not read.
    for name in path:
        found = next((child for child in element if local_name(child) == name), None)
        if found is None:
            return None
        element = found
    return attribute(element, "val")


def _numbering_id(element: Element) -> str | None:
    return _value_at(element, "pPr", "numPr", "numId")


def _shown_children(element: Element) -> Iterator[Element]:
    if local_name(element) == "AlternateContent":
        # Word stores a text box twice; only one of the two versions may be read.
        chosen = next((item for item in element if local_name(item) == "Choice"), None)
        yield from element if chosen is None else (chosen,)
        return
    for child in element:
        name = local_name(child)
        if name not in _NOT_SHOWN and not name.endswith("Pr"):
            yield child


def _nearest(element: Element, name: str) -> Iterator[Element]:
    for child in _shown_children(element):
        if local_name(child) == name:
            yield child
        else:
            yield from _nearest(child, name)
