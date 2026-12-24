from pypdfium2 import raw

class PdfiumError(RuntimeError):
    err_code: int | None

class PdfTextPage:
    def get_text_bounded(self) -> str: ...

class PdfPage:
    raw: raw.FPDF_PAGE
    def get_textpage(self) -> PdfTextPage: ...

class PdfDocument:
    raw: raw.FPDF_DOCUMENT
    def __init__(self, input: bytes) -> None: ...
    def __len__(self) -> int: ...
    def __getitem__(self, index: int) -> PdfPage: ...
