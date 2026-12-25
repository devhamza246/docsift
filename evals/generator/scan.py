"""Turn a text PDF into a noisy image-only PDF (no text layer)."""

import io
import random

import pymupdf
from PIL import Image, ImageChops, ImageEnhance, ImageFilter

DPI = 110
JPEG_QUALITY = 70


def _name_image(doc: pymupdf.Document, page: pymupdf.Page) -> None:
    """Give the page's only image a fixed name: PyMuPDF makes up a new one per call, so equal seeds gave unequal files."""
    [(xref, *_, name, _filter)] = page.get_images()
    [contents] = page.get_contents()
    doc.update_stream(contents, doc.xref_stream(contents).replace(f"/{name} ".encode(), b"/scan "))
    doc.xref_set_key(page.xref, "Resources", f"<</XObject<</scan {xref} 0 R>>>>")


def to_scan(pdf: bytes, rng: random.Random) -> bytes:
    src = pymupdf.open(stream=pdf, filetype="pdf")
    out = pymupdf.open()
    try:
        for page in src:
            pix = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY, alpha=False)
            img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            img = img.rotate(rng.uniform(-2, 2), resample=Image.BICUBIC, fillcolor=255)
            img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 0.9)))
            noise = Image.frombytes("L", img.size, rng.randbytes(img.width * img.height))
            img = Image.blend(img, noise, 0.04)
            img = ImageEnhance.Contrast(img).enhance(rng.uniform(0.82, 1.1))
            img = ImageEnhance.Brightness(img).enhance(rng.uniform(0.94, 1.03))
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=JPEG_QUALITY)
            new = out.new_page(width=page.rect.width, height=page.rect.height)
            new.insert_image(new.rect, stream=buf.getvalue())
            _name_image(out, new)
        out.set_metadata({})
        return out.tobytes(garbage=4, deflate=True, no_new_id=True)
    finally:
        src.close()
        out.close()
