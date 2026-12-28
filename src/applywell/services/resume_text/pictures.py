from io import BytesIO
from typing import Final

from PIL import Image
from pypdfium2 import PdfPage

from applywell.schemas.resumes import ResumeLimits, ResumePictures
from applywell.services.resume_text.pdf import opened_pdf

# Small print stays readable at this size, and models that see pictures shrink larger ones.
LONG_SIDE_PIXELS: Final = 2000
JPEG_QUALITY: Final = 80

# Pillow loads its file formats on first use, which is after new files can no longer be opened.
Image.preinit()


def take_pictures(data: bytes, limits: ResumeLimits) -> ResumePictures:
    with opened_pdf(data, limits) as pdf:
        return ResumePictures(pages=tuple(_picture(pdf[index]) for index in range(len(pdf))))


def _picture(page: PdfPage) -> bytes:
    scale = LONG_SIDE_PIXELS / max(page.get_size())
    file = BytesIO()
    page.render(scale=scale, grayscale=True).to_pil().save(
        file, format="JPEG", quality=JPEG_QUALITY
    )
    return file.getvalue()
