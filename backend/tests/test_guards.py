import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.api.guards import RateLimiter, check_upload, client_ip, spend_ok
from app.config import get_settings
from app.models import SpendDay
from datetime import UTC, datetime
from decimal import Decimal


def _req(headers: dict[str, str], peer="9.9.9.9") -> Request:
    scope = {
        "type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 1234),
    }
    return Request(scope)


def test_check_upload_detects_mime_by_magic(text_pdf, png_bytes, jpeg_bytes):
    assert check_upload(text_pdf, "x.txt") == "application/pdf"
    assert check_upload(png_bytes, "x.pdf") == "image/png"
    assert check_upload(jpeg_bytes, "x") == "image/jpeg"


def test_check_upload_rejections(text_pdf, encrypted_pdf):
    with pytest.raises(HTTPException) as e:
        check_upload(b"hello", "a.pdf")
    assert e.value.status_code == 415
    with pytest.raises(HTTPException) as e:
        check_upload(b"%PDF-1.4" + b"0" * (6 * 1024 * 1024), "a.pdf")
    assert e.value.status_code == 413
    with pytest.raises(HTTPException) as e:
        check_upload(encrypted_pdf, "a.pdf")
    assert e.value.status_code == 422


def test_rate_limiter_window():
    now = [0.0]
    rl = RateLimiter(2, clock=lambda: now[0])
    assert rl.hit("a") is None and rl.hit("a") is None
    assert rl.hit("a") >= 1
    assert rl.hit("b") is None
    now[0] = 61
    assert rl.hit("a") is None


def test_client_ip_trust():
    r = _req({"X-Forwarded-For": "1.1.1.1, 2.2.2.2", "CF-Connecting-IP": "3.3.3.3"})
    assert client_ip(r, False) == "9.9.9.9"
    assert client_ip(r, True) == "3.3.3.3"
    assert client_ip(_req({"X-Forwarded-For": " 1.1.1.1 , 2.2.2.2"}), True) == "1.1.1.1"
    assert client_ip(_req({}), True) == "9.9.9.9"


def test_spend_ok(db_session):
    assert spend_ok(db_session)
    db_session.add(SpendDay(day=datetime.now(UTC).date(), usd=Decimal(str(get_settings().daily_spend_cap_usd))))
    db_session.commit()
    assert not spend_ok(db_session)


def test_rate_limiter_key_cap_evicts_expired_then_oldest():
    now = [0.0]
    rl = RateLimiter(5, clock=lambda: now[0])
    rl.MAX_KEYS = 4
    for i, k in enumerate("abcd"):
        now[0] = i
        rl.hit(k)
    now[0] = 62  # a, b, c expired (hit at 0,1,2); d (3) still live
    rl.hit("e")
    assert set(rl._hits) == {"d", "e"}
    for k in "fg":
        now[0] += 1
        rl.hit(k)
    assert len(rl._hits) == 4
    now[0] += 1
    rl.hit("h")  # nothing expired: oldest key (d) evicted, cap holds
    assert len(rl._hits) == 4 and "d" not in rl._hits and "h" in rl._hits


def _huge_page_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page(width=14400, height=14400).insert_text((72, 72), "Invoice 1")
    return doc.tobytes()


def _huge_image_pdf() -> bytes:
    import struct
    import zlib

    import pymupdf

    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    w = h = 6000  # 36M pixels, far above the cap; compresses to a few KB
    raw = zlib.compress((b"\x00" + b"\xff" * w) * h, 1)
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", raw) + chunk(b"IEND", b""))
    doc = pymupdf.open()
    doc.new_page().insert_image(pymupdf.Rect(50, 50, 300, 300), stream=png)
    return doc.tobytes()


def test_upload_rejects_oversized_page_area():
    from app.api.guards import inspect_upload

    with pytest.raises(HTTPException) as e:
        inspect_upload(_huge_page_pdf())
    assert e.value.status_code == 422 and e.value.detail == "Page is too large."


def test_upload_rejects_oversized_embedded_image():
    from app.api.guards import inspect_upload

    with pytest.raises(HTTPException) as e:
        inspect_upload(_huge_image_pdf())
    assert e.value.status_code == 422 and e.value.detail == "Page is too large."


def test_upload_accepts_a4_and_a0_pages(text_pdf):
    import pymupdf

    from app.api.guards import inspect_upload

    doc = pymupdf.open()
    doc.new_page(width=595, height=842)
    doc.new_page(width=2384, height=3370)  # A0 still fits the cap at 110 dpi
    assert inspect_upload(doc.tobytes())[1] == 2
    assert inspect_upload(text_pdf)[1] == 2


def test_daily_window_limiter():
    now = [0.0]
    rl = RateLimiter(1, clock=lambda: now[0], window=86400)
    assert rl.hit("a") is None
    now[0] = 3600
    assert rl.hit("a") == 82800
    now[0] = 86401
    assert rl.hit("a") is None


def test_upload_check_stops_a_file_that_never_finishes(monkeypatch, text_pdf):
    from app.api import guards
    from app.pipeline import isolated

    seen = []
    monkeypatch.setattr(isolated, "page_count", lambda data, **kw: seen.append(kw) or 1)
    guards.inspect_upload(text_pdf)
    assert seen and seen[0]["timeout_s"] < 10  # the UI gives up on an API call after 10 s
