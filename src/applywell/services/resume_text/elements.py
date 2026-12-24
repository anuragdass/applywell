from xml.etree.ElementTree import Element


def local_name(element: Element) -> str:
    return element.tag.rpartition("}")[2]


def attribute(element: Element, name: str) -> str | None:
    # Matched by local name, so that strict and transitional Office namespaces both work.
    for key, value in element.attrib.items():
        if key.rpartition("}")[2] == name:
            return value
    return None
