import json

import httpx
import pytest

import api
import views
from conftest import PNG

DOC_ID = "11111111-1111-1111-1111-111111111111"
ITEM_ID = "22222222-2222-2222-2222-222222222222"
EVIL = "<script>alert(1)</script><img src=x onerror=alert(2)>"


def texts(at):
    out = []
    for kind in ("markdown", "text", "caption", "info", "warning", "error", "success"):
        out += [e.value for e in getattr(at, kind)]
    return " ".join(out)


def review_item(**kw):
    base = {"id": ITEM_ID, "document_id": DOC_ID, "original_name": "inv.png", "doc_type": "invoice",
            "field": "total", "value": "12.50", "confidence": 0.4, "evidence": "Total: 12.50"}
    return {**base, **kw}


def doc_payload(**kw):
    base = {
        "id": DOC_ID, "status": "needs_review", "status_reason": None, "type": "invoice", "pages": 1,
        "is_scanned": False, "original_name": "inv.png", "created_at": "2026-11-18T10:00:00+00:00",
        "extraction": {"fields": {
            "total": {"value": "12.50", "confidence": 0.9, "evidence": "Total 12.50", "flags": [], "review": False},
            "vendor": {"value": EVIL, "confidence": 0.3, "evidence": "ev", "flags": ["low"], "review": True},
            "line_items": {"value": [{"description": {"value": "Pen", "confidence": 1}, "amount": {"value": "1.00", "confidence": 1}}]},
        }, "issues": ["Totals mismatch"], "model": "m", "escalated": False},
        "usage": [], "total_cost_usd": "0.012000", "total_latency_ms": 2300,
    }
    return {**base, **kw}


def test_upload_tab_shows_third_party_notice(app_test):
    at = app_test().run()
    assert not at.exception
    t = texts(at)
    assert "third-party model API (Anthropic)" in t


def test_upload_tab_shows_visitor_visibility_notice(app_test):
    t = texts(app_test().run())
    assert "visible to other visitors" in t and "wiped periodically" in t
    assert "sensitive or real personal" in t


def test_demo_paused_banner_shown(app_test, stub):
    stub.set("GET", "/status", json={"status": "demo_paused", "spend_today_usd": "5.000000",
                                     "cap_usd": "5.000000", "resets_at": "2026-11-19T00:00:00+00:00", "pending": 0})
    at = app_test().run()
    assert any("paused" in e.value for e in at.error)


def test_review_tab_lists_open_items(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG, headers={"content-type": "image/png"})
    at = app_test().run()
    assert not at.exception
    assert at.text_input(key=f"in_{ITEM_ID}").value == "12.50"
    assert "Total: 12.50" in texts(at)
    assert "inv.png" in texts(at)
    assert len(at.get("image")) >= 1


def test_save_correction_posts_value_to_api(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", json={"id": ITEM_ID, "status": "done", "document_status": "reviewed"})
    at = app_test().run()
    at.text_input(key=f"in_{ITEM_ID}").set_value("13.00")
    at.button(key=f"save_{ITEM_ID}").click().run()
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert post.url.path == f"/review/{ITEM_ID}"
    assert json.loads(post.content) == {"value": "13.00"}


def test_review_422_detail_shown_inline(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", status=422, json={"detail": "Not a valid amount."})
    at = app_test().run()
    at.button(key=f"save_{ITEM_ID}").click().run()
    assert any(e.value == "Not a valid amount." for e in at.error)


def test_review_409_shows_already_reviewed(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", status=409, json={"detail": "Already reviewed."})
    at = app_test().run()
    at.button(key=f"save_{ITEM_ID}").click().run()
    assert "Already reviewed" in texts(at)


def test_line_items_review_uses_json_text_area(app_test, stub):
    rows = [{"description": {"value": "Pen", "confidence": 0.5}, "amount": {"value": "1.00", "confidence": 1}}]
    stub.set("GET", "/review", json=[review_item(field="line_items", value=rows)])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", json={"id": ITEM_ID, "status": "done", "document_status": "reviewed"})
    at = app_test().run()
    area = at.text_area(key=f"in_{ITEM_ID}")
    assert json.loads(area.value) == [{"description": "Pen", "amount": "1.00"}]
    at.button(key=f"save_{ITEM_ID}").click().run()
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert json.loads(post.content)["value"] == [{"description": "Pen", "amount": "1.00"}]


def test_queue_full_message(app_test, stub):
    stub.set("POST", "/documents", status=503, json={"detail": "queue_full"})
    at = app_test().run()
    at.file_uploader(key="uploader").upload("a.png", PNG, "image/png").run()
    at.button[0].click().run()
    assert any(r.method == "POST" and r.url.path == "/documents" for r in stub.requests)
    assert any("queue is full" in w.value for w in at.warning)


def test_result_view_shows_fields_status_and_issues(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload())
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    assert any("Totals mismatch" in w.value for w in at.warning)
    assert "$0.012000" in texts(at) and "2300 ms" in texts(at)
    assert len(at.dataframe) >= 2


def test_unsupported_shows_status_reason(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(
        status="unsupported", status_reason="Not an invoice or receipt.", extraction=None))
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert any("Not an invoice or receipt." in w.value for w in at.warning)


def test_markup_in_values_and_filenames_not_rendered_as_html(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(original_name=EVIL))
    stub.set("GET", "/documents", json=[{"id": DOC_ID, "original_name": EVIL, "type": "invoice",
                                         "status": "saved", "created_at": "x", "total_cost_usd": "0.1"}])
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    assert "<script>" not in " ".join(e.value for e in at.markdown)
    assert "<script>" not in " ".join(e.value for e in list(at.error) + list(at.warning) + list(at.info))
    src = open(api.__file__.replace("api.py", "app.py")).read()
    assert "unsafe_allow_html" not in src


def test_xff_forwarded_from_cf_header_and_overwritten(app_test, stub):
    stub.headers = {"cf-connecting-ip": "203.0.113.9", "x-forwarded-for": "198.51.100.1, 10.0.0.1"}
    app_test().run()
    reqs = [r for r in stub.requests if r.url.path == "/status"]
    assert reqs and all(r.headers.get_list("x-forwarded-for") == ["203.0.113.9"] for r in stub.requests)


def test_xff_first_entry_used_without_cf_and_not_appended(stub):
    stub.headers = {"x-forwarded-for": "198.51.100.1, 10.0.0.1"}
    stub.set("GET", "/status", json={"status": "ok"})
    api.get_status()
    assert stub.requests[-1].headers.get_list("x-forwarded-for") == ["198.51.100.1"]


def test_xff_omitted_when_no_visitor_headers(stub):
    stub.headers = {}
    api.get_status()
    assert "x-forwarded-for" not in stub.requests[-1].headers


def test_confidence_color_boundaries():
    assert views.confidence_color(0.8) == views.GREEN
    assert views.confidence_color(1.0) == views.GREEN
    assert views.confidence_color(0.79) == views.AMBER
    assert views.confidence_color(0.5) == views.AMBER
    assert views.confidence_color(0.49) == views.RED
    assert views.confidence_color(None) == "gray"


def test_field_rows_and_line_items():
    f = doc_payload()["extraction"]["fields"]
    rows = views.field_rows(f)
    assert [r["Field"] for r in rows] == ["total", "vendor"]
    assert rows[1]["Review"] == "needs review" and rows[1]["Flags"] == "low"
    assert views.line_item_rows(f) == [{"description": "Pen", "amount": "1.00"}]


def test_history_tab_lists_documents(app_test, stub):
    stub.set("GET", "/documents", json=[{"id": DOC_ID, "original_name": "inv.png", "type": "invoice",
                                         "status": "saved", "created_at": "2026-11-18T10:00:00", "total_cost_usd": "0.010000"}])
    at = app_test().run()
    assert not at.exception
    assert any(len(df.value) == 1 for df in at.dataframe)


def test_error_mapping(stub):
    stub.set("GET", "/status", status=429, json={"detail": "Too many requests."}, headers={"Retry-After": "7"})
    with pytest.raises(api.RateLimited) as e:
        api.get_status()
    assert e.value.retry_after == 7


def test_render_pages_caps_pdf_at_five_and_passes_images_through():
    import pymupdf

    pdf = pymupdf.open()
    for _ in range(7):
        pdf.new_page()
    pages = views.render_pages(pdf.tobytes())
    assert len(pages) == 5 and pages[0][:4] == b"\x89PNG"
    assert views.render_pages(PNG) == [PNG]
