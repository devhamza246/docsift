"""Text extraction and scanned-page detection for PDFs and single images."""

from dataclasses import dataclass

import math
import struct

import pymupdf

SCANNED_TEXT_THRESHOLD = 30  # fewer characters than this + an image => scanned
STAMPED_TEXT_THRESHOLD = 250  # fewer than this on top of a page-filling image: a stamp or header, not the content
PAGE_IMAGE_COVERAGE = 0.5
PICTURE_COVERAGE = 0.05  # smaller ones are mostly logos and icons
MIN_OUTLINE_PATHS = 20  # almost no text but this many drawn shapes: text converted to outlines

MAX_RENDER_PIXELS = 25_000_000  # cap for decoded images and rendered pages
MIN_DPI, MAX_DPI = 36, 200
MAX_IMAGE_EDGE = 2576  # the API scales larger images down to this anyway
JPEG_QUALITY = 85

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
    has_picture: bool = False  # a text page with a picture on it, whose words the text does not have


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


RENDER_CHECK_DPI = 110  # the default render_page dpi used for extraction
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


def _picture_areas(page: pymupdf.Page) -> list[float]:
    return [abs(pymupdf.Rect(i["bbox"]) & page.rect) for i in page.get_image_info()]


def _picture_share(page: pymupdf.Page) -> float:
    """How much of the page its largest picture covers, 0 to 1."""
    return max(_picture_areas(page), default=0) / (abs(page.rect) or 1)


def _needs_vision(page: pymupdf.Page, chars: int) -> bool:
    """True when the page's text layer is not its content, so the page has to be read as an image."""
    if chars < SCANNED_TEXT_THRESHOLD:
        if page.get_images(full=True):
            return True
        return sum(1 for kind, _ in page.get_bboxlog() if kind.endswith("path")) >= MIN_OUTLINE_PATHS
    if chars < STAMPED_TEXT_THRESHOLD:
        return _picture_share(page) >= PAGE_IMAGE_COVERAGE
    return False


def extract_pages(data: bytes) -> list[PageText]:
    if _kind(data) != "pdf":
        _check_image(data)
        return [PageText(index=0, text="", is_scanned=True)]
    doc = _open_pdf(data)
    try:
        pages = []
        for i, page in enumerate(doc):
            text = page.get_text("text").strip()
            scanned = _needs_vision(page, len(text))
            # all pictures together: one picture is often stored as many strips
            pictures = sum(_picture_areas(page)) >= PICTURE_COVERAGE * abs(page.rect)
            pages.append(PageText(i, text, scanned, not scanned and pictures))
        return pages
    except Exception:
        raise UnreadableDocument("The PDF could not be read.") from None
    finally:
        doc.close()


def _render_image(data: bytes, kind: str) -> bytes:
    """An uploaded image as the model should see it: upright, at most MAX_IMAGE_EDGE, RGB.

    Small PNGs are sent as they are. Everything else is redrawn (which applies the EXIF rotation phones record)
    and encoded as JPEG: a phone photo as PNG would be larger than the API accepts.
    """
    try:
        width, height = _image_size(data, kind)
        if kind == "png" and max(width, height) <= MAX_IMAGE_EDGE:
            return data
        with pymupdf.open(stream=data, filetype=kind) as doc:
            page = doc[0]
            zoom = min(max(width, height), MAX_IMAGE_EDGE) / max(page.rect.width, page.rect.height)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csRGB, alpha=False)
            return pix.tobytes("jpeg", jpg_quality=JPEG_QUALITY)
    except Exception:
        raise UnreadableDocument("The image could not be read.") from None


def render_page(data: bytes, index: int, dpi: int = 110) -> bytes:
    """PNG for a PDF page, PNG or JPEG for an uploaded image."""
    dpi = max(MIN_DPI, min(MAX_DPI, dpi))
    kind = _kind(data)
    if kind != "pdf":
        _check_image(data)
        if index != 0:
            raise UnreadableDocument("Page out of range.")
        return _render_image(data, kind)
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
