"""Text extraction and scanned-page detection for PDFs and single images."""

from dataclasses import dataclass

import math
import struct

import pymupdf

SCANNED_TEXT_THRESHOLD = 30  # fewer characters than this + an image => scanned

MAX_RENDER_PIXELS = 25_000_000  # cap for decoded images and rendered pages
MIN_DPI, MAX_DPI = 36, 200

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


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2 : i + 4])
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        i += 2 + length
    raise ValueError("no SOF marker")


def _image_size(data: bytes, kind: str) -> tuple[int, int]:
    if kind == "png":
        if data[12:16] != b"IHDR":
            raise ValueError("no IHDR")
        return struct.unpack(">II", data[16:24])
    return _jpeg_size(data)


def _check_image(data: bytes) -> pymupdf.Pixmap:
    """Validate header dimensions before decoding, then decode."""
    try:
        width, height = _image_size(data, _kind(data))
    except Exception:
        raise UnreadableDocument("The image could not be read.") from None
    if width <= 0 or height <= 0:
        raise UnreadableDocument("The image could not be read.")
    if width * height > MAX_RENDER_PIXELS:
        raise UnreadableDocument("Image is too large.")
    try:
        pix = pymupdf.Pixmap(data)
        if pix.width <= 0 or pix.height <= 0:
            raise ValueError
        return pix
    except Exception:
        raise UnreadableDocument("The image could not be read.") from None


RENDER_CHECK_DPI = 110  # the default render_page_png dpi used for extraction
MAX_CHECKED_PAGES = 20  # upload limits reject longer documents anyway; bound the work


def _check_render_limits(doc: pymupdf.Document) -> None:
    """Reject pages that would render, or embed an image, above MAX_RENDER_PIXELS."""
    try:
        for i in range(min(doc.page_count, MAX_CHECKED_PAGES)):
            page = doc[i]
            area_pt = page.rect.width * page.rect.height
            if area_pt * (RENDER_CHECK_DPI / 72) ** 2 > MAX_RENDER_PIXELS:
                raise UnreadableDocument("Page is too large.")
            for img in page.get_images(full=True):
                if img[2] * img[3] > MAX_RENDER_PIXELS:
                    raise UnreadableDocument("Page is too large.")
    except UnreadableDocument:
        raise
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None


def page_count(data: bytes) -> int:
    if _kind(data) != "pdf":
        _check_image(data)
        return 1
    doc = _open_pdf(data)
    try:
        _check_render_limits(doc)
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


def _image_to_png(pix: pymupdf.Pixmap) -> bytes:
    try:
        if pix.colorspace is None or pix.colorspace.n not in (1, 3):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        return pix.tobytes("png")
    except Exception:
        raise UnreadableDocument("The image could not be read.") from None


def render_page_png(data: bytes, index: int, dpi: int = 110) -> bytes:
    dpi = max(MIN_DPI, min(MAX_DPI, dpi))
    kind = _kind(data)
    if kind != "pdf":
        pix = _check_image(data)
        if index != 0:
            raise UnreadableDocument("Page out of range.")
        if kind == "png":
            return data
        return _image_to_png(pix)
    doc = _open_pdf(data)
    try:
        if not 0 <= index < doc.page_count:
            raise UnreadableDocument("Page out of range.")
        page = doc[index]
        area_pt = page.rect.width * page.rect.height
        if area_pt <= 0:
            raise UnreadableDocument("The PDF could not be read.")
        if area_pt * (dpi / 72) ** 2 > MAX_RENDER_PIXELS:
            dpi = math.floor(72 * math.sqrt(MAX_RENDER_PIXELS / area_pt))
            if dpi < MIN_DPI:
                raise UnreadableDocument("Page is too large.")
        return page.get_pixmap(dpi=dpi).tobytes("png")
    except UnreadableDocument:
        raise
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None
    finally:
        doc.close()
