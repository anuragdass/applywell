import posixpath
import zlib
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from io import BytesIO
from xml.etree.ElementTree import Element, ParseError
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from pydantic import BaseModel, ConfigDict

from applywell.schemas.resumes import ResumeLimits, ResumeProblem
from applywell.services.resume_text.elements import attribute, local_name
from applywell.services.resume_text.errors import ResumeTextError

CONTENT_TYPES_PART = "[Content_Types].xml"
# Macro-enabled documents declare another content type, so they are refused.
MAIN_DOCUMENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
)


# What zipfile and the XML parser raise for a malformed file. A refused DTD is a ValueError.
_MALFORMED = (
    BadZipFile,
    zlib.error,
    EOFError,
    ParseError,
    LookupError,
    RuntimeError,
    ValueError,
)


@contextmanager
def _malformed_means_damaged() -> Generator[None]:
    try:
        yield
    except _MALFORMED:
        raise ResumeTextError(ResumeProblem.DAMAGED) from None


class Relationship(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    id: str
    kind: str
    target: str


class WordPackage:
    def __init__(self, data: bytes, limits: ResumeLimits) -> None:
        with _malformed_means_damaged():
            self._archive = ZipFile(BytesIO(data))
        self._limits = limits
        entries = self._archive.infolist()
        if (
            len(entries) > limits.max_archive_entries
            or sum(entry.file_size for entry in entries) > limits.max_unpacked_bytes
        ):
            raise ResumeTextError(ResumeProblem.TOO_LARGE)
        # Other methods decompress without an output bound.
        if any(entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for entry in entries):
            raise ResumeTextError(ResumeProblem.DAMAGED)
        self._names = frozenset(self._archive.namelist())

    def part(self, name: str) -> Element:
        limit = self._limits.max_xml_part_bytes
        with _malformed_means_damaged():
            if self._archive.getinfo(name).file_size > limit:
                raise ResumeTextError(ResumeProblem.TOO_LARGE)
            with self._archive.open(name) as stream:
                # read() without a bound inflates everything before cutting to the declared size.
                content = stream.read(limit)
            try:
                return fromstring(content, forbid_dtd=True)
            except OSError:
                # An unusual declared encoding needs a codec file, which can no longer be opened.
                raise ResumeTextError(ResumeProblem.DAMAGED) from None

    def __contains__(self, name: str) -> bool:
        return name in self._names

    def main_part_name(self) -> str:
        if CONTENT_TYPES_PART in self:
            for declaration in self.part(CONTENT_TYPES_PART):
                if attribute(declaration, "ContentType") == MAIN_DOCUMENT_TYPE:
                    return (attribute(declaration, "PartName") or "").lstrip("/")
        raise ResumeTextError(ResumeProblem.UNSUPPORTED_TYPE)

    def relationships(self, name: str) -> Iterator[Relationship]:
        folder, filename = posixpath.split(name)
        rels = posixpath.join(folder, "_rels", f"{filename}.rels")
        if rels not in self:
            return
        for element in self.part(rels):
            if local_name(element) != "Relationship":
                continue
            target = attribute(element, "Target") or ""
            if attribute(element, "TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, target)).lstrip("/")
            yield Relationship(
                id=attribute(element, "Id") or "",
                kind=(attribute(element, "Type") or "").rpartition("/")[2],
                target=target,
            )
