"""Text extraction and scanned-page detection for PDFs and single images."""

from dataclasses import dataclass

import pymupdf

SCANNED_TEXT_THRESHOLD = 30  # fewer characters than this + an image => scanned

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PDF_MAGIC = b"%PDF-"


class UnreadableDocument(Exception):
    """The upload cannot be processed. `reason` is safe to show to a user."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PageText:
    index: int
    text: str
    is_scanned: bool


def _kind(data: bytes) -> str:
    head = data[:1024]
    if head.startswith(_PNG_MAGIC):
        return "png"
    if head.startswith(_JPEG_MAGIC):
        return "jpeg"
    if _PDF_MAGIC in head:  # PDF header may be preceded by a little junk
        return "pdf"
    raise UnreadableDocument("Unsupported or unreadable file; upload a PDF, PNG or JPEG.")


def _open_pdf(data: bytes) -> pymupdf.Document:
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass or doc.is_encrypted:
            doc.close()
            raise UnreadableDocument("The PDF is password-protected.")
        if doc.page_count == 0:
            doc.close()
            raise UnreadableDocument("The PDF has no pages.")
        return doc
    except UnreadableDocument:
        raise
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None


def _check_image(data: bytes) -> None:
    try:
        pix = pymupdf.Pixmap(data)
        if pix.width <= 0 or pix.height <= 0:
            raise ValueError
    except Exception:
        raise UnreadableDocument("The image could not be read.") from None


def page_count(data: bytes) -> int:
    if _kind(data) != "pdf":
        _check_image(data)
        return 1
    doc = _open_pdf(data)
    try:
        return doc.page_count
    finally:
        doc.close()


def extract_pages(data: bytes) -> list[PageText]:
    if _kind(data) != "pdf":
        _check_image(data)
        return [PageText(index=0, text="", is_scanned=True)]
    doc = _open_pdf(data)
    try:
        pages = []
        for i, page in enumerate(doc):
            text = page.get_text("text").strip()
            scanned = len(text) < SCANNED_TEXT_THRESHOLD and bool(page.get_images(full=True))
            pages.append(PageText(index=i, text=text, is_scanned=scanned))
        return pages
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None
    finally:
        doc.close()


def render_page_png(data: bytes, index: int, dpi: int = 110) -> bytes:
    kind = _kind(data)
    if kind != "pdf":
        _check_image(data)
        if index != 0:
            raise UnreadableDocument("Page out of range.")
        if kind == "png":
            return data
        return pymupdf.Pixmap(data).tobytes("png")
    doc = _open_pdf(data)
    try:
        if not 0 <= index < doc.page_count:
            raise UnreadableDocument("Page out of range.")
        return doc[index].get_pixmap(dpi=dpi).tobytes("png")
    except UnreadableDocument:
        raise
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None
    finally:
        doc.close()
