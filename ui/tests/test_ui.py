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


def with_documents(app_test, *ids):
    """A session that has already uploaded these documents."""
    at = app_test()
    at.session_state["my_docs"] = list(ids)
    return at


def review_item(**kw):
    base = {"id": ITEM_ID, "document_id": DOC_ID, "original_name": "inv.png", "doc_type": "invoice",
            "extraction_id": "e1", "pages": [1], "field": "total", "value": "12.50", "confidence": 0.4, "evidence": "Total: 12.50"}
    return {**base, **kw}


def doc_payload(**kw):
    base = {
        "id": DOC_ID, "status": "needs_review", "status_reason": None, "type": "invoice", "pages": 1,
        "is_scanned": False, "original_name": "inv.png", "created_at": "2026-11-18T10:00:00+00:00",
        "page_report": None,
        "extractions": [{"type": "invoice", "pages": [1], "fields": {
            "total": {"value": "12.50", "confidence": 0.9, "evidence": "Total 12.50", "flags": [], "review": False},
            "vendor": {"value": EVIL, "confidence": 0.3, "evidence": "ev", "flags": ["low"], "review": True},
            "line_items": {"value": [{"description": {"value": "Pen", "confidence": 1}, "amount": {"value": "1.00", "confidence": 1}}]},
        }, "issues": ["Totals mismatch"], "model": "m", "escalated": False}],
        "usage": [], "total_cost_usd": "0.012000", "total_latency_ms": 2300,
    }
    return {**base, **kw}


def test_upload_tab_shows_third_party_notice(app_test):
    at = app_test().run()
    assert not at.exception
    t = texts(at)
    assert "third-party model API (Anthropic)" in t


def test_upload_tab_says_who_sees_a_document_and_for_how_long(app_test):
    t = texts(app_test().run())
    assert "not shown to other visitors" in t and "30 minutes" in t and "up to 6 hours" in t
    assert "sensitive or real personal" in t


def test_demo_paused_banner_shown(app_test, stub):
    stub.set("GET", "/status", json={"status": "demo_paused", "spend_today_usd": "5.000000",
                                     "cap_usd": "5.000000", "resets_at": "2026-11-19T00:00:00+00:00", "pending": 0})
    at = app_test().run()
    assert any("paused" in e.value for e in at.error)


def test_review_tab_lists_open_items(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG, headers={"content-type": "image/png"})
    at = with_documents(app_test, DOC_ID).run()
    assert not at.exception
    assert at.text_input(key=f"in_{ITEM_ID}").value == "12.50"
    assert "Total: 12.50" in texts(at)
    assert "inv.png" in texts(at)
    assert len(at.get("image")) >= 1


def test_save_correction_posts_value_to_api(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", json={"id": ITEM_ID, "status": "done", "document_status": "reviewed"})
    at = with_documents(app_test, DOC_ID).run()
    at.text_input(key=f"in_{ITEM_ID}").set_value("13.00")
    at.button(key=f"save_{ITEM_ID}").click().run()
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert post.url.path == f"/review/{ITEM_ID}"
    assert json.loads(post.content) == {"value": "13.00"}


def test_review_422_detail_shown_inline(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", status=422, json={"detail": "Not a valid amount."})
    at = with_documents(app_test, DOC_ID).run()
    at.button(key=f"save_{ITEM_ID}").click().run()
    assert any(e.value == views.safe_md("Not a valid amount.") for e in at.error)


def test_review_409_shows_already_reviewed(app_test, stub):
    stub.set("GET", "/review", json=[review_item()])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", status=409, json={"detail": "Already reviewed."})
    at = with_documents(app_test, DOC_ID).run()
    at.button(key=f"save_{ITEM_ID}").click().run()
    assert "Already reviewed" in texts(at)


def test_line_items_review_uses_json_text_area(app_test, stub):
    rows = [{"description": {"value": "Pen", "confidence": 0.5}, "amount": {"value": "1.00", "confidence": 1}}]
    stub.set("GET", "/review", json=[review_item(field="line_items", value=rows)])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", json={"id": ITEM_ID, "status": "done", "document_status": "reviewed"})
    at = with_documents(app_test, DOC_ID).run()
    area = at.text_area(key=f"in_{ITEM_ID}")
    assert json.loads(area.value) == [{"description": "Pen", "amount": "1.00"}]
    at.button(key=f"save_{ITEM_ID}").click().run()
    post = [r for r in stub.requests if r.method == "POST"][0]
    assert json.loads(post.content)["value"] == [{"description": "Pen", "amount": "1.00"}]


def test_queue_full_message(app_test, stub):
    stub.set("POST", "/documents", status=503, json={"detail": "queue_full"})
    at = app_test().run()
    at.file_uploader(key="uploader").upload("a.png", PNG, "image/png").run()
    at.button(key="upload_btn").click().run()
    assert any(r.method == "POST" and r.url.path == "/documents" for r in stub.requests)
    assert any("queue is full" in w.value for w in at.warning)


def test_result_view_shows_fields_status_and_issues(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload())
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    assert any("Totals mismatch" in w.value for w in at.text)
    assert "$0.012000" in texts(at) and "2300 ms" in texts(at)
    table = next(h for h in at.get("html") if 'aria-label="Extracted fields"' in h.proto.body)
    assert "<script>" not in table.proto.body and "&lt;script&gt;" in table.proto.body
    assert "needs review" in table.proto.body


def test_unsupported_shows_status_reason(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(
        status="unsupported", status_reason="Not an invoice or receipt.", extractions=[]))
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert "Not an invoice or receipt." in " ".join(t.value for t in at.text)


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
    f = doc_payload()["extractions"][0]["fields"]
    rows = views.field_rows(f)
    assert [r["Field"] for r in rows] == ["total", "vendor"]
    assert rows[1]["Review"] == "needs review" and rows[1]["Flags"] == "low"
    assert views.line_item_rows(f) == [{"description": "Pen", "amount": "1.00"}]


def items(*rows, **kw):
    cells = [{k: {"value": v, "confidence": 0.9} for k, v in row.items()} for row in rows]
    return {"line_items": {"value": cells, "confidence": 0.9, **kw}}


def test_what_the_payment_is_for_comes_before_the_other_fields(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload())
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    bodies = [h.proto.body for h in at.get("html")]
    what = next(i for i, b in enumerate(bodies) if "What the payment is for" in b)
    assert "Pen" in bodies[what]
    assert what < next(i for i, b in enumerate(bodies) if 'aria-label="Extracted fields"' in b)


def test_items_show_the_whole_text_escaped():
    long = "Garden set " + "with many parts, " * 20
    out = views.items_html("invoice", items({"description": long + EVIL, "quantity": None, "unit_price": None, "amount": 5}))
    assert long in out and "<script>" not in out and "&lt;script&gt;" in out


def test_items_leave_out_columns_that_are_empty_on_every_row():
    out = views.items_html("receipt", items({"description": "Pen", "quantity": None, "unit_price": None, "amount": 5}))
    assert "Item" in out and "Amount" in out
    assert "Quantity" not in out and "Unit price" not in out
    out = views.items_html("receipt", items({"description": "Pen", "quantity": 2, "unit_price": None, "amount": 5}))
    assert "Quantity" in out and "Unit price" not in out


def test_items_say_so_when_they_need_a_check():
    row = {"description": "Pen", "amount": 5}
    assert "needs review" in views.items_html("receipt", items(row, review=True))
    assert "needs review" not in views.items_html("receipt", items(row, review=False))


@pytest.mark.parametrize("kind", ["invoice", "receipt"])
def test_a_bill_without_items_says_so(kind):
    for fields in ({}, {"line_items": {"value": None}}, items({"description": None, "amount": None})):
        assert "Docsift did not find what the payment is for." in views.items_html(kind, fields)


def test_an_agreement_has_no_items_section():
    assert views.items_html("agreement", {}) == ""


def details(*entries):
    return {"other_details": {"value": [
        {"label": label, "value": value, "page": page, "found": found} for label, value, page, found in entries
    ]}}


def test_other_details_are_shown_after_the_fields_and_not_among_them(app_test, stub):
    doc = doc_payload()
    doc["extractions"][0]["fields"].update(details(("Order number", "PO-7781", 1, True)))
    stub.set("GET", f"/documents/{DOC_ID}", json=doc)
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    bodies = [h.proto.body for h in at.get("html")]
    fields = next(i for i, b in enumerate(bodies) if 'aria-label="Extracted fields"' in b)
    other = next(i for i, b in enumerate(bodies) if 'aria-label="Other details"' in b)
    assert fields < other and "PO-7781" in bodies[other]
    assert "other_details" not in bodies[fields] and "PO-7781" not in bodies[fields]


def test_other_details_are_escaped_and_doubtful_ones_marked():
    out = views.details_html(details(("a", EVIL, 1, None), ("b", "PO-1", 1, False)))
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert out.count("check this") == 1 and out.index("PO-1") < out.index("check this")


def test_other_details_name_the_page_only_when_there_are_several():
    assert "Page" not in views.details_html(details(("a", "x", 2, None), ("b", "y", 2, None)))
    assert "Page" in views.details_html(details(("a", "x", 1, None), ("b", "y", 2, None)))


@pytest.mark.parametrize("fields", [{}, None, {"other_details": {"value": []}}, {"other_details": {"value": None}}])
def test_no_other_details_no_section(fields):
    assert views.details_html(fields) == ""


@pytest.mark.parametrize("complete, value, said", [
    (False, [{"label": "a", "value": "x", "page": 1, "found": None}], True), (False, [], True),
    (True, [{"label": "a", "value": "x", "page": 1, "found": None}], False), (True, [], False),
])
def test_the_page_says_when_details_may_be_missing(complete, value, said):
    out = views.details_html({"other_details": {"value": value, "complete": complete}})
    assert ("There may be more details on the page" in out) is said and (out == "") is (complete and not value)


def test_no_history_tab_and_documents_list_not_fetched(app_test, stub):
    at = app_test().run()
    assert not at.exception
    assert [t.label for t in at.tabs] == ["Upload", "Review queue"]
    assert not any(r.url.path == "/documents" and r.method == "GET" for r in stub.requests)


def test_fresh_result_scrolls_into_view_but_a_reload_does_not(app_test, stub):
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved"))
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not any("ds-result" in str(i.proto) for i in at.get("iframe"))  # plain rerun: no scroll
    at.session_state["pending_poll"] = True
    at.run()
    assert any("ds-result" in str(i.proto) for i in at.get("iframe"))


def test_scroll_script_respects_reduced_motion_and_does_not_steal_focus():
    import scroll

    js = scroll.SCRIPT
    assert "prefers-reduced-motion: reduce" in js
    assert "preventScroll" in js
    assert "innerHeight" in js  # skipped when the result is already on screen
    assert "wheel" in js  # a visitor who scrolls themselves wins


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


PAYLOAD = "![x](http://evil/x.png) [x](javascript:alert(1))"


def md_rendering_text(at):
    out = []
    for kind in ("markdown", "warning", "error", "info", "success", "caption", "title", "header", "subheader"):
        out += [e.value for e in getattr(at, kind)]
    return " ".join(out)


def test_issue_and_status_reason_not_rendered_as_markdown(app_test, stub):
    payload = doc_payload(status_reason=PAYLOAD, status="failed")
    payload["extractions"][0]["issues"] = [f"Bad value {PAYLOAD}"]
    stub.set("GET", f"/documents/{DOC_ID}", json=payload)
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    assert "evil" not in md_rendering_text(at) and "javascript" not in md_rendering_text(at)
    assert any(PAYLOAD in t.value for t in at.text)


def test_review_error_and_field_text_is_escaped(app_test, stub):
    stub.set("GET", "/review", json=[review_item(field=PAYLOAD)])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    stub.set("POST", f"/review/{ITEM_ID}", status=422, json={"detail": PAYLOAD})
    at = with_documents(app_test, DOC_ID).run()
    at.button(key=f"save_{ITEM_ID}").click().run()
    assert "![x](" not in md_rendering_text(at)
    assert "[x](" not in md_rendering_text(at)


def test_safe_md_escapes_all_punctuation():
    assert views.safe_md(PAYLOAD) == "".join("\\" + c if c in "!()[]:/." else c for c in PAYLOAD)
    assert views.safe_md("plain 123") == "plain 123"


def poll_setup(monkeypatch, stub, every=0.01, max_s=0.5):
    monkeypatch.setattr(views, "POLL_EVERY", every)
    monkeypatch.setattr(views, "POLL_MAX", max_s)
    stub.set("POST", "/documents", status=202, json={"id": DOC_ID})


def start_upload(app_test):
    at = app_test().run()
    at.file_uploader(key="uploader").upload("a.png", PNG, "image/png").run()
    return at


def test_polling_reaches_terminal_status(app_test, stub, monkeypatch):
    poll_setup(monkeypatch, stub)
    n = {"c": 0}

    def doc(_req):
        n["c"] += 1
        status = "processing" if n["c"] < 3 else "saved"
        return httpx.Response(200, json=doc_payload(status=status))

    stub.routes[("GET", f"/documents/{DOC_ID}")] = doc
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    assert not at.exception and n["c"] >= 3
    assert "$0.012000" in texts(at)


def test_polling_timeout_shows_info(app_test, stub, monkeypatch):
    poll_setup(monkeypatch, stub, max_s=0.05)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="processing"))
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    assert any("Still processing" in i.value for i in at.info)
    assert "pending_poll" not in at.session_state


def test_polling_tolerates_transient_errors_then_succeeds(app_test, stub, monkeypatch):
    poll_setup(monkeypatch, stub)
    n = {"c": 0}

    def doc(_req):
        n["c"] += 1
        if n["c"] <= 2:
            return httpx.Response(503, json={"detail": "x"})
        return httpx.Response(200, json=doc_payload(status="saved"))

    stub.routes[("GET", f"/documents/{DOC_ID}")] = doc
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    assert not at.exception and "$0.012000" in texts(at)


def test_polling_error_mid_poll_shown_without_crash(app_test, stub, monkeypatch):
    poll_setup(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", status=503, json={"detail": "boom"})
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    assert not at.exception and len(at.error) == 1
    assert "pending_poll" not in at.session_state


def test_polling_resumes_on_rerun(app_test, stub, monkeypatch):
    poll_setup(monkeypatch, stub)
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved"))
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.session_state["pending_poll"] = True
    at.run()
    assert "$0.012000" in texts(at) and "pending_poll" not in at.session_state


def test_only_the_opened_document_is_downloaded(app_test, stub):
    ids = [f"00000000-0000-0000-0000-00000000000{i}" for i in range(7)]
    stub.set("GET", "/review", json=[review_item(id=f"{i:032x}", document_id=d) for i, d in enumerate(ids)])
    for d in ids:
        stub.set("GET", f"/documents/{d}/file", content=PNG)
    at = with_documents(app_test, *ids).run()

    def downloads():
        return [r.url.path for r in stub.requests if r.url.path.endswith("/file")]

    assert not at.exception and downloads() == [f"/documents/{ids[0]}/file"]
    at.selectbox(key="review_pick").select(ids[3]).run()
    at.run()
    assert downloads() == [f"/documents/{ids[0]}/file", f"/documents/{ids[3]}/file"]  # cached on rerun
    assert at.text_input(key=f"in_{3:032x}").value == "12.50"


def test_review_queue_asks_only_for_documents_of_this_visit(app_test, stub):
    at = app_test().run()
    assert not [r for r in stub.requests if r.url.path == "/review"]  # nothing uploaded, nothing to ask for
    stub.set("POST", "/documents", status=202, json={"id": DOC_ID})
    stub.set("GET", f"/documents/{DOC_ID}", json=doc_payload(status="saved"))
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    post = next(r for r in stub.requests if r.method == "POST" and r.url.path == "/documents")
    review = [r for r in stub.requests if r.url.path == "/review"][-1]
    assert review.url.params.get_list("document_id") == [DOC_ID]
    assert len(post.headers["x-visitor"]) >= 20 and post.headers["x-visitor"] == at.session_state["visitor"]


def test_real_context_headers_path_without_seeded_headers(app_test, stub):
    # AppTest cannot seed st.context.headers, so only the unseeded real path is exercised:
    # it must not crash and must not invent an X-Forwarded-For.
    import conftest

    api._request_headers = conftest.ORIG_REQUEST_HEADERS
    at = app_test().run()
    assert not at.exception
    assert stub.requests and all("x-forwarded-for" not in r.headers for r in stub.requests)


def test_clamp_dpi_never_exceeds_pixel_cap():
    assert views.clamp_dpi(612 * 792, 60) == 60
    dpi = views.clamp_dpi(14400 * 14400, 60)
    assert dpi is None or (14400 * 14400) * (dpi / 72) ** 2 <= views.MAX_RENDER_PIXELS
    dpi = views.clamp_dpi(8000 * 8000, 60)
    assert dpi is not None and 36 <= dpi < 60
    assert (8000 * 8000) * (dpi / 72) ** 2 <= views.MAX_RENDER_PIXELS
    assert views.clamp_dpi(0, 60) is None


def test_render_pages_skips_a_page_too_large_to_render():
    import pymupdf

    pdf = pymupdf.open()
    pdf.new_page(width=14400, height=14400)
    pdf.new_page(width=595, height=842)
    pages = views.render_pages(pdf.tobytes())
    assert len(pages) == 1 and pages[0][:4] == b"\x89PNG"


def test_fields_table_html_escapes_and_marks_evidence():
    rows = views.field_rows({"vendor": {"value": "A<b>", "confidence": 0.3, "evidence": "from A<b> Ltd", "flags": ["low"], "review": True}})
    out = views.fields_table_html(rows)
    assert "<b>" not in out and "<mark>A&lt;b&gt;</mark>" in out
    assert 'class="ds-review"' in out and "0.30" in out


def test_field_rows_carry_stagger_index_for_row_entrance():
    rows = views.field_rows({"a": {"value": "1", "confidence": 0.9}, "b": {"value": "2", "confidence": 0.4}})
    out = views.fields_table_html(rows)
    assert 'style="--i:0"' in out and 'style="--i:1"' in out


def test_stagger_index_is_capped_so_long_tables_do_not_wait():
    rows = views.field_rows({f"f{n}": {"value": str(n), "confidence": 0.9} for n in range(40)})
    out = views.fields_table_html(rows)
    assert f'style="--i:{views.STAGGER_MAX}"' in out and f'style="--i:{views.STAGGER_MAX + 1}"' not in out


def test_all_motion_is_gated_behind_no_preference():
    import style

    css = style.CSS
    gate = css.index("@media (prefers-reduced-motion:no-preference){")
    assert css.count("@keyframes") > 0
    assert css.index("@keyframes") > gate  # no animation exists outside the gate
    assert "transition" not in css[:gate].replace("transition:none", "")


def test_content_clears_the_opaque_header_and_guide_buttons_sit_together():
    import re
    import style

    css = style.CSS
    # The header is opaque and 3.75rem tall: content must start below it or the masthead title is cut off.
    pad = re.search(r'\[data-testid="stMainBlockContainer"\]\{[^}]*padding:([\d.]+)rem', css)
    assert pad and 3.75 < float(pad.group(1)) <= 4.75  # clears the header with a small gap, not a big one
    # Start / No thanks must not be spread across fixed-width columns.
    assert re.search(r'st-key-guide_card[^{]*\[data-testid="stHorizontalBlock"\]\{[^}]*justify-content:flex-start', css)


def test_scan_html_is_static_and_hidden_from_screen_readers():
    import style

    out = style.scan_html("Reading the document")
    assert 'aria-hidden="true"' in out and "ds-scan" in out and "Reading the document" in out


def test_expired_result_shows_a_friendly_message(app_test, stub):
    at = app_test()
    at.session_state["doc_id"] = DOC_ID  # the stub has no such document: 404
    at.run()
    assert not at.exception
    assert any("expired" in i.value for i in at.info)
    assert "doc_id" not in at.session_state


def test_tour_is_injected_with_4_to_7_steps_and_a_started_guard(app_test):
    import json as _json

    at = app_test().run()
    src = next(i.proto.srcdoc for i in at.get("iframe") if "tour-root" in i.proto.srcdoc)
    cfg = _json.loads(src.split("const cfg = ")[1].split(";\n")[0])
    assert cfg["id"] == "docsift" and 4 <= len(cfg["steps"]) <= 7 and cfg["guard"] == ".st-key-result"


def test_favicon_is_the_header_logo_mark_and_all_icon_files_exist():
    import struct
    from pathlib import Path

    import style

    icons = Path(__file__).resolve().parents[1] / "static" / "icons"
    assert (icons / "favicon.svg").read_text().strip() == style.FAVICON_SVG
    mark_body = style.MARK_SVG.split(">", 1)[1].rsplit("</svg>", 1)[0]
    assert mark_body in style.FAVICON_SVG  # same drawing as the header logo, on the masthead navy
    for name, size in (("favicon-16.png", 16), ("favicon-32.png", 32), ("favicon-64.png", 64), ("apple-touch-icon.png", 180)):
        data = (icons / name).read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", data[16:24]) == (size, size), name
    for _rel, _type, _sizes, href in style.ICON_LINKS:
        assert (icons.parent / href.removeprefix("app/static/")).is_file(), href


def test_app_sets_page_icon_and_injects_the_icon_links(app_test):
    from pathlib import Path

    src = Path(__file__).resolve().parents[1].joinpath("app.py").read_text()
    assert "page_icon=" in src
    at = app_test().run()
    assert not at.exception
    injected = [i.proto.srcdoc for i in at.get("iframe") if "apple-touch-icon" in i.proto.srcdoc]
    assert injected and "favicon.svg" in injected[0]


def test_preview_is_rendered_in_a_process_that_can_be_stopped(monkeypatch):
    import subprocess

    import pymupdf

    import render

    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "hello")
    data = pdf.tobytes()
    assert render.pages(data) == views.render_pages(data)
    assert render.pages(PNG) == [PNG]
    monkeypatch.setattr(render, "TIMEOUT_S", 0.001)
    with pytest.raises(subprocess.TimeoutExpired):
        render.pages(data)


def test_every_ui_module_is_in_the_image():
    from pathlib import Path

    ui = Path(api.__file__).parent
    dockerfile = (ui / "Dockerfile").read_text()
    for f in ui.glob("*.py"):
        assert f"ui/{f.name}" in dockerfile, f.name


def test_daily_limit_message_does_not_count_seconds(app_test, stub):
    stub.set("POST", "/documents", status=429, headers={"Retry-After": "70000"},
             json={"detail": "Daily upload limit reached for this demo."})
    at = start_upload(app_test)
    at.button(key="upload_btn").click().run()
    assert any("Daily upload limit" in w.value and "tomorrow" in w.value for w in at.warning)
    assert not any("70000" in w.value for w in at.warning)


# ---- several documents in one file -----------------------------------------


def receipt(total, page):
    cell = {"value": total, "confidence": 0.9, "evidence": f"Total {total}", "flags": [], "review": False}
    return {"type": "receipt", "pages": [page], "fields": {"total": cell}, "issues": [], "model": "m", "escalated": False}


def page(n, outcome, kind=None):
    return {"page": n, "outcome": outcome, "type": kind}


def mixed_file(**kw):
    return doc_payload(status="saved", type=None, pages=5, extractions=[receipt("12.00", 2), receipt("30.00", 3)], **{
        "page_report": [page(1, "skipped"), page(2, "read", "receipt"), page(3, "read", "receipt"), page(4, "blank"),
                        page(5, "failed", "invoice")], **kw})


def html_of(at):
    return " ".join(h.proto.body for h in at.get("html"))


def shown(app_test, stub, payload):
    stub.set("GET", f"/documents/{DOC_ID}", json=payload)
    at = app_test()
    at.session_state["doc_id"] = DOC_ID
    at.run()
    assert not at.exception
    return at


def test_page_lines_say_what_was_read_and_why_the_rest_was_not():
    assert views.page_lines(mixed_file()["page_report"]) == [
        ("Page 1", "Skipped", "It is not an invoice, a receipt or a service agreement.", "no"),
        ("Page 2", "Read", "Receipt", "ok"),
        ("Page 3", "Read", "Receipt", "ok"),
        ("Page 4", "Skipped", "It is blank.", "no"),
        ("Page 5", "Not read", "It looks like an invoice, but reading it failed. Try uploading this page alone.", "bad"),
    ]


def test_page_summary_counts_pages_and_documents():
    assert views.page_summary(mixed_file()) == "Docsift checked all 5 pages. It read 2 of them and found 2 documents."
    one = doc_payload(pages=2, extractions=[{**receipt("1", 1), "pages": [1, 2]}],
                      page_report=[page(1, "read", "receipt"), page(2, "read", "receipt")])
    assert views.page_summary(one) == "Docsift checked all 2 pages. It read 2 of them and found 1 document."


def test_part_title_names_the_type_and_pages():
    assert views.part_title("receipt", [3]) == "Receipt (page 3)"
    assert views.part_title("agreement", [1, 2, 3]) == "Service agreement (pages 1 to 3)"
    assert views.part_title("invoice", [1, 3]) == "Invoice (pages 1 and 3)"
    assert views.part_title("invoice", [1, 2, 4]) == "Invoice (pages 1, 2 and 4)"
    assert views.part_title("invoice", None) == "Invoice"


def test_result_lists_the_pages_then_each_document(app_test, stub):
    at = shown(app_test, stub, mixed_file())
    body = html_of(at)
    assert "ds-pages" in body and "It is blank." in body
    assert [s.value for s in at.subheader][-2:] == ["Receipt (page 2)", "Receipt (page 3)"]
    assert body.index("ds-pages") < body.index("12.00") < body.index("30.00")


def test_a_single_page_result_has_no_page_list_or_document_titles(app_test, stub):
    at = shown(app_test, stub, doc_payload())
    assert 'class="ds-pages"' not in html_of(at)
    assert [s.value for s in at.subheader] == ["Try a sample"]
    assert any("Type: invoice" in t.value for t in at.text)


def test_unsupported_file_still_lists_every_page(app_test, stub):
    at = shown(app_test, stub, doc_payload(status="unsupported", type=None, pages=2, extractions=[], status_reason="None of the pages.",
                                           page_report=[page(1, "skipped"), page(2, "skipped")]))
    assert html_of(at).count("It is not an invoice") == 2


def test_review_fields_are_grouped_by_document_inside_a_file(app_test, stub):
    stub.set("GET", "/review", json=[
        review_item(doc_type="receipt", extraction_id="e1", pages=[2]),
        review_item(id="3" * 32, doc_type="receipt", extraction_id="e2", pages=[3], value="30.00"),
    ])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=PNG)
    at = with_documents(app_test, DOC_ID).run()
    assert not at.exception
    titles = [s.value for s in at.subheader]
    assert titles[-2:] == ["Receipt (page 2)", "Receipt (page 3)"]
    assert at.text_input(key="in_" + "3" * 32).value == "30.00"


def test_the_only_document_in_review_is_named_when_the_file_has_several_pages(app_test, stub):
    import pymupdf

    pdf = pymupdf.open()
    pdf.new_page()
    pdf.new_page()
    stub.set("GET", "/review", json=[review_item(doc_type="receipt", pages=[2])])
    stub.set("GET", f"/documents/{DOC_ID}/file", content=pdf.tobytes())
    at = with_documents(app_test, DOC_ID).run()
    assert at.subheader[-1].value == "Receipt (page 2)"
