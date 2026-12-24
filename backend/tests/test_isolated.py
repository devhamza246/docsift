"""Parsing of untrusted files happens in a killable child process."""

import time

import pytest

from app.pipeline import isolated, text
from app.pipeline.text import UnreadableDocument


def nested_forms_pdf(depth: int = 10, fan: int = 16) -> bytes:
    """A few KB that ask the renderer for fan**depth operations. They paint nothing: painted shapes are kept in memory,
    so a fast machine would reach the memory limit before the time limit this file is meant to hit."""
    objs = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R/Resources<</XObject<</F 5 0 R>>>>>>",
        b"<</Length 5>>stream\n/F Do\nendstream",
    ]
    for i in range(depth):
        last = i == depth - 1
        body = (b"q Q " if last else b"/F Do ") * fan
        res = b"" if last else b"/Resources<</XObject<</F %d 0 R>>>>" % (6 + i)
        objs.append(b"<</Type/XObject/Subtype/Form/BBox[0 0 612 792]%s/Length %d>>stream\n%s\nendstream" % (res, len(body), body))
    out, offsets = b"%PDF-1.4\n", []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj" % n + obj + b"endobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)


def test_same_results_as_in_process(mixed_pdf, png_bytes):
    assert isolated.page_count(mixed_pdf) == text.page_count(mixed_pdf)
    assert isolated.extract_pages(mixed_pdf) == text.extract_pages(mixed_pdf)
    assert isolated.render_page(mixed_pdf, 1, dpi=80) == text.render_page(mixed_pdf, 1, dpi=80)
    assert isolated.render_page(png_bytes, 0) == png_bytes


def test_user_safe_reason_survives(encrypted_pdf):
    with pytest.raises(UnreadableDocument) as e:
        isolated.page_count(encrypted_pdf)
    assert e.value.reason == "The PDF is password-protected."


@pytest.mark.parametrize("call", [isolated.extract_pages, lambda d: isolated.render_page(d, 0)])
def test_document_that_never_finishes_is_stopped(monkeypatch, call):
    monkeypatch.setattr(isolated, "TIMEOUT_S", 2)
    start = time.monotonic()
    with pytest.raises(UnreadableDocument) as e:
        call(nested_forms_pdf())
    assert time.monotonic() - start < 6
    assert e.value.reason == "The document took too long to read."


def test_child_gets_no_secrets(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    assert not {"ANTHROPIC_API_KEY", "DATABASE_URL"} & set(isolated.child_env())


def test_largest_accepted_photo_fits_the_memory_limit():
    from test_text import _corner, _photo

    assert _corner(isolated.render_page(_photo(5700, 4300), 0))[0] == 2576
