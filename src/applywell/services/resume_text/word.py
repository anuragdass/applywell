import re
from collections.abc import Iterator
from xml.etree.ElementTree import Element

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text.cleaning import clean_text
from applywell.services.resume_text.document import Document
from applywell.services.resume_text.elements import attribute, local_name
from applywell.services.resume_text.errors import ResumeTextError
from applywell.services.resume_text.package import Relationship, WordPackage
from applywell.services.resume_text.word_body import WordBody, list_style_ids

_NOTE_PARTS = frozenset({"footnotes", "endnotes"})
_HYPERLINK_FIELD = re.compile(r'HYPERLINK\s+"([^"]+)"')


def read_word(data: bytes, limits: ResumeLimits) -> Document:
    package = WordPackage(data, limits)
    main_name = package.main_part_name()
    main = package.part(main_name)
    relationships = {item.id: item for item in package.relationships(main_name)}
    styles = next((item for item in relationships.values() if item.kind == "styles"), None)
    body = WordBody(list_style_ids(package.part(styles.target)) if styles else frozenset())

    parts = [
        *_referenced_parts(main, "headerReference", relationships),
        main_name,
        *_referenced_parts(main, "footerReference", relationships),
        # Notes are extra, so a listed part that is absent does not spoil the rest.
        *(
            item.target
            for item in relationships.values()
            if item.kind in _NOTE_PARTS and item.target in package
        ),
    ]
    texts: list[str] = []
    links: list[str] = []
    for name in dict.fromkeys(parts):
        root = main if name == main_name else package.part(name)
        texts.append(clean_text("\n".join(_lines(body, root))))
        links.extend(_links(root, package.relationships(name)))
    # First-page, even and default headers often repeat each other.
    joined = "\n\n".join(text for text in dict.fromkeys(texts) if text)
    return Document(format="docx", body=joined, links=tuple(links), page_count=None)


def _lines(body: WordBody, root: Element) -> list[str]:
    try:
        return list(body.lines(root))
    except RecursionError:
        raise ResumeTextError(ResumeProblem.DAMAGED) from None


def _referenced_parts(
    main: Element, reference: str, relationships: dict[str, Relationship]
) -> Iterator[str]:
    for element in main.iter():
        if local_name(element) != reference:
            continue
        relationship = relationships.get(attribute(element, "id") or "")
        if relationship is None:
            raise ResumeTextError(ResumeProblem.DAMAGED)
        yield relationship.target


def _links(root: Element, relationships: Iterator[Relationship]) -> Iterator[str]:
    targets = {item.id: item.target for item in relationships if item.kind == "hyperlink"}
    instructions: list[str] = []
    for element in root.iter():
        # Text hyperlinks and clickable pictures both point at a relationship id.
        for key, value in element.attrib.items():
            if key.endswith("relationships}id") and value in targets:
                # Word keeps the part of an address after "#" apart from the rest.
                anchor = attribute(element, "anchor")
                target = targets[value]
                yield f"{target.partition('#')[0]}#{anchor}" if anchor else target
        if local_name(element) == "instrText":
            instructions.append(element.text or "")
        elif local_name(element) == "fldSimple":
            instructions.append(attribute(element, "instr") or "")
    yield from _HYPERLINK_FIELD.findall("".join(instructions))
