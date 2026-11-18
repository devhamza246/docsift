import pytest

from app.pipeline.text import (
    PageText,
    UnreadableDocument,
    extract_pages,
    page_count,
    render_page_png,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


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
        render_page_png(encrypted_pdf, 0)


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


def test_render_page_png_returns_png_header(text_pdf):
    assert render_page_png(text_pdf, 1).startswith(PNG_MAGIC)


def test_render_page_png_out_of_range(text_pdf):
    with pytest.raises(UnreadableDocument):
        render_page_png(text_pdf, 5)


def test_png_input_is_single_scanned_page(png_bytes):
    assert extract_pages(png_bytes) == [PageText(index=0, text="", is_scanned=True)]
    assert render_page_png(png_bytes, 0) == png_bytes


def test_jpeg_input_is_scanned_and_rendered_as_png(jpeg_bytes):
    assert jpeg_bytes.startswith(b"\xff\xd8\xff")
    assert extract_pages(jpeg_bytes) == [PageText(index=0, text="", is_scanned=True)]
    assert render_page_png(jpeg_bytes, 0).startswith(PNG_MAGIC)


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


def test_cmyk_jpeg_renders_as_png():
    import pymupdf

    pix = pymupdf.Pixmap(pymupdf.csCMYK, pymupdf.IRect(0, 0, 32, 32), False)
    pix.set_rect(pix.irect, (10, 200, 30, 0))
    jpeg = pix.tobytes("jpeg")
    assert extract_pages(jpeg)[0].is_scanned
    assert render_page_png(jpeg, 0).startswith(PNG_MAGIC)


def test_huge_png_header_rejected_without_decode():
    with pytest.raises(UnreadableDocument) as exc:
        extract_pages(_png_header(60000, 60000))
    assert "too large" in exc.value.reason
    with pytest.raises(UnreadableDocument):
        render_page_png(_png_header(60000, 60000), 0)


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

    png = render_page_png(_pdf_with_page(8000, 8000), 0)
    pix = pymupdf.Pixmap(png)
    assert pix.width * pix.height <= MAX_RENDER_PIXELS


def test_oversized_page_rejected():
    with pytest.raises(UnreadableDocument) as exc:
        render_page_png(_pdf_with_page(14400, 14400), 0)
    assert "too large" in exc.value.reason


def test_dpi_is_clamped(text_pdf):
    assert render_page_png(text_pdf, 0, dpi=100000).startswith(PNG_MAGIC)
    assert render_page_png(text_pdf, 0, dpi=0).startswith(PNG_MAGIC)


def test_bad_indexes(text_pdf, png_bytes):
    with pytest.raises(UnreadableDocument):
        render_page_png(text_pdf, -1)
    with pytest.raises(UnreadableDocument):
        render_page_png(png_bytes, 1)
