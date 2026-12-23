import pytest

from app.pipeline.text import (
    PageText,
    UnreadableDocument,
    extract_pages,
    page_count,
    render_page,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"


def test_text_pdf_pages_not_scanned(text_pdf):
    pages = extract_pages(text_pdf)
    assert [p.index for p in pages] == [0, 1]
    assert all(not p.is_scanned for p in pages)
    assert "Acme Corporation" in pages[0].text


def test_image_only_pdf_page_is_scanned(image_pdf):
    pages = extract_pages(image_pdf)
    assert pages == [PageText(index=0, text="", is_scanned=True)]


def test_mixed_pdf_marks_only_image_pages_scanned(mixed_pdf):
    pages = extract_pages(mixed_pdf)
    assert [p.is_scanned for p in pages] == [False, True]


def test_blank_page_is_not_scanned(blank_page_pdf):
    pages = extract_pages(blank_page_pdf)
    assert pages == [PageText(index=0, text="", is_scanned=False)]


def test_encrypted_pdf_raises_unreadable(encrypted_pdf):
    with pytest.raises(UnreadableDocument) as exc:
        extract_pages(encrypted_pdf)
    assert "password" in exc.value.reason.lower()
    with pytest.raises(UnreadableDocument):
        page_count(encrypted_pdf)
    with pytest.raises(UnreadableDocument):
        render_page(encrypted_pdf, 0)


def test_garbage_bytes_raise_unreadable():
    for junk in (b"definitely not a document", b""):
        with pytest.raises(UnreadableDocument):
            extract_pages(junk)
        with pytest.raises(UnreadableDocument):
            page_count(junk)


def test_zero_page_pdf_raises_unreadable(zero_page_pdf):
    with pytest.raises(UnreadableDocument):
        extract_pages(zero_page_pdf)
    with pytest.raises(UnreadableDocument):
        page_count(zero_page_pdf)


def test_page_count(text_pdf, png_bytes):
    assert page_count(text_pdf) == 2
    assert page_count(png_bytes) == 1


def test_render_page_returns_png_header(text_pdf):
    assert render_page(text_pdf, 1).startswith(PNG_MAGIC)


def test_render_page_out_of_range(text_pdf):
    with pytest.raises(UnreadableDocument):
        render_page(text_pdf, 5)


def test_png_input_is_single_scanned_page(png_bytes):
    assert extract_pages(png_bytes) == [PageText(index=0, text="", is_scanned=True)]
    assert render_page(png_bytes, 0) == png_bytes


def test_jpeg_input_is_scanned_and_rendered_as_jpeg(jpeg_bytes):
    assert jpeg_bytes.startswith(b"\xff\xd8\xff")
    assert extract_pages(jpeg_bytes) == [PageText(index=0, text="", is_scanned=True)]
    assert render_page(jpeg_bytes, 0).startswith(JPEG_MAGIC)


def test_corrupt_image_raises_unreadable():
    with pytest.raises(UnreadableDocument):
        extract_pages(b"\x89PNG\r\n\x1a\nnot really")


def _png_header(width, height):
    import struct, zlib

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13) + b"IHDR" + ihdr
        + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    )


def _pdf_with_page(w, h):
    import pymupdf

    doc = pymupdf.open()
    doc.new_page(width=w, height=h)
    return doc.tobytes()


def test_cmyk_jpeg_renders_as_rgb_jpeg():
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csCMYK, pymupdf.IRect(0, 0, 32, 32), False)
    pix.set_rect(pix.irect, (10, 200, 30, 0))
    jpeg = pix.tobytes("jpeg")
    assert extract_pages(jpeg)[0].is_scanned
    out = render_page(jpeg, 0)
    assert out.startswith(JPEG_MAGIC) and pymupdf.Pixmap(out).n == 3


def test_huge_png_header_rejected_without_decode():
    with pytest.raises(UnreadableDocument) as exc:
        extract_pages(_png_header(60000, 60000))
    assert "too large" in exc.value.reason
    with pytest.raises(UnreadableDocument):
        render_page(_png_header(60000, 60000), 0)


def test_huge_jpeg_header_rejected(jpeg_bytes):
    import struct

    i = jpeg_bytes.index(b"\xff\xc0") if b"\xff\xc0" in jpeg_bytes else jpeg_bytes.index(b"\xff\xc2")
    patched = jpeg_bytes[: i + 5] + struct.pack(">HH", 60000, 60000) + jpeg_bytes[i + 9 :]
    with pytest.raises(UnreadableDocument) as exc:
        extract_pages(patched)
    assert "too large" in exc.value.reason


def test_large_page_rendered_at_reduced_dpi():
    from app.pipeline.text import MAX_RENDER_PIXELS
    import pymupdf

    png = render_page(_pdf_with_page(8000, 8000), 0)
    pix = pymupdf.Pixmap(png)
    assert pix.width * pix.height <= MAX_RENDER_PIXELS


def test_oversized_page_rejected():
    with pytest.raises(UnreadableDocument) as exc:
        render_page(_pdf_with_page(14400, 14400), 0)
    assert "too large" in exc.value.reason


def test_dpi_is_clamped(text_pdf):
    assert render_page(text_pdf, 0, dpi=100000).startswith(PNG_MAGIC)
    assert render_page(text_pdf, 0, dpi=0).startswith(PNG_MAGIC)


def test_bad_indexes(text_pdf, png_bytes):
    with pytest.raises(UnreadableDocument):
        render_page(text_pdf, -1)
    with pytest.raises(UnreadableDocument):
        render_page(png_bytes, 1)


# ---- phone photos ------------------------------------------------------------


def _photo(width: int, height: int, orientation: int | None = None, fmt: str = "JPEG") -> bytes:
    """A noisy photo with a red block in the top left corner of the stored pixels."""
    import io
    import os

    from PIL import Image

    noise = Image.frombytes("RGB", (width // 4, height // 4), os.urandom(width // 4 * (height // 4) * 3))
    im = noise.resize((width, height))
    im.paste((255, 0, 0), (0, 0, width // 5, height // 5))
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    out = io.BytesIO()
    im.save(out, fmt, exif=exif)
    return out.getvalue()


def _corner(img: bytes) -> tuple[int, int, str]:
    import pymupdf

    pix = pymupdf.Pixmap(img)
    w, h = pix.width, pix.height
    points = {"tl": (w // 20, h // 20), "tr": (w - w // 20, h // 20)}
    red = [k for k, xy in points.items() if pix.pixel(*xy)[0] > 200 and max(pix.pixel(*xy)[1:]) < 60]
    return w, h, ",".join(red)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_large_photo_is_scaled_to_what_the_model_can_use(fmt):
    out = render_page(_photo(4000, 3000, fmt=fmt), 0)
    assert _corner(out) == (2576, 1932, "tl")
    assert len(out) < 4_000_000  # the API takes 10 MB of base64 per image


def test_phone_rotation_is_applied():
    assert _corner(render_page(_photo(1200, 800, orientation=6), 0)) == (800, 1200, "tr")


def test_small_images_are_not_enlarged(png_bytes):
    assert render_page(png_bytes, 0) == png_bytes
    assert _corner(render_page(_photo(1200, 800), 0))[:2] == (1200, 800)


# ---- pages whose text layer is not the content -------------------------------


def _stamped_scan(text: str) -> bytes:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80), False)
    pix.set_rect(pix.irect, (240, 240, 240))
    page.insert_image(page.rect, pixmap=pix)
    page.insert_textbox(pymupdf.Rect(40, 40, 560, 760), text)
    return doc.tobytes()


def test_scan_with_a_stamp_is_scanned_but_a_searchable_scan_is_text():
    assert extract_pages(_stamped_scan("Received 12 March 2026 by the accounts department"))[0].is_scanned
    assert not extract_pages(_stamped_scan("Item one two three four five 10.00 " * 20))[0].is_scanned


def test_short_text_page_with_a_logo_is_text():
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 80), False)
    page.insert_image(pymupdf.Rect(20, 20, 120, 80), pixmap=pix)
    page.insert_text((72, 200), "Invoice 17, total 40.00 USD, due 2026-04-01")
    assert not extract_pages(doc.tobytes())[0].is_scanned


def test_text_drawn_as_outlines_is_scanned():
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(40):
        page.draw_line((50 + i * 5, 100), (52 + i * 5, 110))
    assert extract_pages(doc.tobytes())[0].is_scanned
