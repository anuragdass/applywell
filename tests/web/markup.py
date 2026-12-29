from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import PurePosixPath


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


@lru_cache(maxsize=8)
def elements(page: str) -> tuple[Element, ...]:
    collector = _Collector()
    collector.feed(page)
    return tuple(collector.elements)


def assert_forms_can_be_told_apart(page: str) -> None:
    identifiers = [item.attributes.get("id") for item in elements(page) if item.tag == "form"]
    assert all(identifiers), "a form has no id"
    assert len(identifiers) == len(set(identifiers)), "two forms share an id"


def assert_ids_are_distinct(page: str) -> None:
    counted = Counter(item.attributes["id"] for item in elements(page) if "id" in item.attributes)
    assert [identifier for identifier, count in counted.items() if count > 1] == []


def assert_a_missing_answer_can_be_shown(page: str) -> None:
    found = elements(page)
    if any("/htmx-" in (item.attributes.get("src") or "") for item in found):
        for identifier in ("notices", "no-answer", "no-next-page"):
            assert [item.attributes.get("id") for item in found].count(identifier) == 1, (
                f"a page with htmx needs one {identifier}"
            )


def assert_a_file_can_be_sent(page: str) -> None:
    found = elements(page)
    if any(item.attributes.get("enctype") == "multipart/form-data" for item in found):
        scripts = [PurePosixPath(item.attributes.get("src") or "").name for item in found]
        needed = ["buttons.js", "fields.js", "upload.js"]
        assert [name for name in scripts if name in needed] == needed, (
            "a page that sends a file needs buttons.js, fields.js, then upload.js"
        )


def element(page: str, identifier: str) -> Element:
    [found] = [item for item in elements(page) if item.attributes.get("id") == identifier]
    return found
