from dataclasses import dataclass
from html.parser import HTMLParser


@dataclass(frozen=True)
class Element:
    tag: str
    attributes: dict[str, str | None]


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.elements: list[Element] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append(Element(tag, dict(attrs)))


def elements(page: str) -> list[Element]:
    collector = _Collector()
    collector.feed(page)
    return collector.elements


def assert_forms_can_be_told_apart(page: str) -> None:
    identifiers = [item.attributes.get("id") for item in elements(page) if item.tag == "form"]
    assert all(identifiers), "a form has no id"
    assert len(identifiers) == len(set(identifiers)), "two forms share an id"


def element(page: str, identifier: str) -> Element:
    [found] = [item for item in elements(page) if item.attributes.get("id") == identifier]
    return found
