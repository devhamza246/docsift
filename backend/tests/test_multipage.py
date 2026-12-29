"""Files with several pages: every page is checked, the supported ones are read, the rest is named."""

import pymupdf
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import select

from app.llm.client import FakeClient, ImageBlock, LLMError, LLMRefusal, TextBlock
from app.models import Extraction, ReviewItem
from conftest import _image_page
from test_pipeline import S, _extractions, _f, _invoice_fields, _reviews, _run, _usage, INVOICE_LINES, make_doc  # noqa: F401

FORM = ["Example Laboratory", "Test request form", "Please bring this form with you."]
TERMS = ["Terms and conditions", "Payment is due within 30 days of the invoice date."]


def _receipt_lines(shop, total):
    return [shop, "Cash receipt", "Date: 2026-05-17", "Currency: USD", f"Total {total}", "Thank you for your visit"]


SHOP_A, SHOP_B = _receipt_lines("Corner Pharmacy", "12.00"), _receipt_lines("Hill Pharmacy", "30.00")


def _receipt(shop, total, confidence=0.95):
    return {
        "merchant": _f(shop, shop), "date": _f("2026-05-17", "Date: 2026-05-17"),
        "currency": _f("USD", "Currency: USD"), "total": _f(total, f"Total {total:.2f}", confidence),
    }


RECEIPT_A, RECEIPT_B = _receipt("Corner Pharmacy", 12.0), _receipt("Hill Pharmacy", 30.0)


def _pdf(*pages) -> bytes:
    """A page per item: a list of lines, None for a blank page, "scan" for an image."""
    doc = pymupdf.open()
    for p in pages:
        if p == "scan":
            _image_page(doc)
        elif p is None:
            doc.new_page()
        else:
            doc.new_page().insert_text((72, 72), "\n".join(p))
    return doc.tobytes()


def _sorted(*types, first=1):
    """"invoice" starts a document, "+invoice" continues one."""
    return {"pages": [
        {"page": first + i, "type": t.lstrip("+"), "continues": t.startswith("+")} for i, t in enumerate(types)
    ]}


def _parts(db_session, doc):
    rows = db_session.scalars(select(Extraction).where(Extraction.document_id == doc.id).order_by(Extraction.position))
    return [(e.type, e.pages) for e in rows]


def _outcomes(doc):
    return [(p["page"], p["outcome"], p["type"]) for p in doc.page_report]


def _text(call):
    return "\n".join(b.text for b in call["content"] if isinstance(b, TextBlock))


def test_supported_pages_behind_an_unsupported_first_page_are_read(db_session, make_doc):
    doc = make_doc(_pdf(FORM, INVOICE_LINES, SHOP_A, SHOP_B))
    llm = FakeClient([_sorted("other", "invoice", "receipt", "receipt"), _invoice_fields(), RECEIPT_A, RECEIPT_B])
    doc = _run(db_session, doc, llm)
    assert (doc.status, doc.status_reason, doc.type, doc.pages) == ("saved", None, None, 4)
    assert _parts(db_session, doc) == [("invoice", [2]), ("receipt", [3]), ("receipt", [4])]
    assert _outcomes(doc) == [(1, "skipped", None), (2, "read", "invoice"), (3, "read", "receipt"), (4, "read", "receipt")]
    # each document is read from its own pages only
    _, invoice, first, second = llm.calls
    assert "INV-1001" in _text(invoice) and "Pharmacy" not in _text(invoice)
    assert "Corner" in _text(first) and "Hill" not in _text(first)
    assert "Hill" in _text(second) and "Laboratory" not in _text(second)


def test_all_pages_are_sorted_in_one_cheap_call(db_session, make_doc):
    long_page = [f"line {i} of a long page of text" for i in range(200)]
    doc = make_doc(_pdf(FORM, long_page, "scan"))
    llm = FakeClient([_sorted("other", "other", "other")])
    doc = _run(db_session, doc, llm)
    [call] = llm.calls
    assert call["model"] == S.haiku_model and call["stage"] == "classify"
    assert [i for i in range(1, 4) if f"Page {i}:" in _text(call)] == [1, 2, 3]
    assert len(_text(call)) < 5000
    assert sum(isinstance(b, ImageBlock) for b in call["content"]) == 1


def test_an_invoice_over_two_pages_stays_one_document(db_session, make_doc):
    doc = make_doc(_pdf(INVOICE_LINES, TERMS))
    llm = FakeClient([_sorted("invoice", "+other"), _invoice_fields()])
    doc = _run(db_session, doc, llm)
    assert (doc.status, doc.type) == ("saved", "invoice")
    assert _parts(db_session, doc) == [("invoice", [1, 2])]
    assert _outcomes(doc) == [(1, "read", "invoice"), (2, "read", "invoice")]
    assert "Page 1:" in _text(llm.calls[1]) and "Page 2:\nTerms" in _text(llm.calls[1])


def test_two_documents_of_one_type_keep_that_type_on_the_file(db_session, make_doc):
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B)), FakeClient([_sorted("receipt", "receipt"), RECEIPT_A, RECEIPT_B]))
    assert doc.type == "receipt" and len(_extractions(db_session, doc)) == 2


def test_a_blank_page_is_skipped_without_asking_the_model(db_session, make_doc):
    doc = make_doc(_pdf(SHOP_A, None, SHOP_B))
    answer = {"pages": [{"page": 1, "type": "receipt", "continues": False}, {"page": 3, "type": "receipt", "continues": False}]}
    llm = FakeClient([answer, RECEIPT_A, RECEIPT_B])
    doc = _run(db_session, doc, llm)
    assert "Page 2" not in _text(llm.calls[0])
    assert _outcomes(doc) == [(1, "read", "receipt"), (2, "blank", None), (3, "read", "receipt")]


def test_one_real_page_among_blank_ones_is_classified_like_a_single_page(db_session, make_doc):
    doc = make_doc(_pdf(None, INVOICE_LINES))
    llm = FakeClient([{"type": "invoice", "reason": "x"}, _invoice_fields()])
    doc = _run(db_session, doc, llm)
    assert doc.status == "saved"
    assert _outcomes(doc) == [(1, "blank", None), (2, "read", "invoice")]


def test_a_file_of_blank_pages_costs_nothing(db_session, make_doc):
    llm = FakeClient([])
    doc = _run(db_session, make_doc(_pdf(None, None)), llm)
    assert doc.status == "unsupported" and llm.calls == []
    assert _outcomes(doc) == [(1, "blank", None), (2, "blank", None)]


def test_no_supported_page_still_lists_every_page(db_session, make_doc):
    doc = _run(db_session, make_doc(_pdf(FORM, TERMS)), FakeClient([_sorted("other", "+other")]))
    assert doc.status == "unsupported" and doc.type is None
    assert doc.status_reason == "None of the pages is an invoice, a receipt or a service agreement."
    assert _outcomes(doc) == [(1, "skipped", None), (2, "skipped", None)]
    assert _extractions(db_session, doc) == []


def test_only_the_scanned_document_goes_to_the_vision_model(db_session, make_doc):
    doc = make_doc(_pdf(INVOICE_LINES, "scan"))
    llm = FakeClient([_sorted("invoice", "receipt"), _invoice_fields(), RECEIPT_A])
    doc = _run(db_session, doc, llm)
    assert [c["model"] for c in llm.calls] == [S.haiku_model, S.haiku_model, S.sonnet_model]
    assert not any(isinstance(b, ImageBlock) for b in llm.calls[1]["content"])
    assert doc.is_scanned is True


def test_one_document_in_doubt_sends_only_its_own_fields_to_review(db_session, make_doc):
    unsure = _receipt("Hill Pharmacy", 30.0, 0.4)
    doc = make_doc(_pdf(SHOP_A, SHOP_B))
    doc = _run(db_session, doc, FakeClient([_sorted("receipt", "receipt"), RECEIPT_A, unsure, unsure]))
    assert doc.status == "needs_review"
    [item] = _reviews(db_session, doc)
    assert item.field == "total"
    assert db_session.get(Extraction, item.extraction_id).pages == [2]


@pytest.mark.parametrize("error", [LLMRefusal(), LLMError("HTTP 400 during extract"), SoftTimeLimitExceeded()])
def test_a_document_that_cannot_be_read_does_not_lose_the_ones_before_it(db_session, make_doc, error):
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B)), FakeClient([_sorted("receipt", "receipt"), RECEIPT_A, error]))
    assert doc.status == "saved" and doc.status_reason is None
    assert _parts(db_session, doc) == [("receipt", [1])]
    assert _outcomes(doc) == [(1, "read", "receipt"), (2, "failed", "receipt")]


def test_reading_goes_on_after_a_document_that_cannot_be_read(db_session, make_doc):
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B)), FakeClient([_sorted("receipt", "receipt"), LLMRefusal(), RECEIPT_B]))
    assert _parts(db_session, doc) == [("receipt", [2])]
    assert _outcomes(doc) == [(1, "failed", "receipt"), (2, "read", "receipt")]


def test_a_timeout_stops_the_remaining_documents(db_session, make_doc):
    llm = FakeClient([_sorted("receipt", "receipt", "receipt"), RECEIPT_A, SoftTimeLimitExceeded(), RECEIPT_B])
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B, SHOP_B)), llm)
    assert len(llm.calls) == 3
    assert [o for _, o, _ in _outcomes(doc)] == ["read", "failed", "failed"]


def test_no_document_could_be_read_fails_the_file(db_session, make_doc):
    llm = FakeClient([_sorted("receipt", "receipt"), LLMRefusal(), LLMRefusal()])
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B)), llm)
    assert (doc.status, doc.status_reason) == ("failed", "The model could not process this document.")
    assert _extractions(db_session, doc) == []


def test_a_temporary_model_error_retries_the_file_and_leaves_nothing_behind(db_session, make_doc):
    doc = make_doc(_pdf(SHOP_A, SHOP_B))
    busy = LLMError("HTTP 529 during extract", retryable=True)
    with pytest.raises(LLMError):
        _run(db_session, doc, FakeClient([_sorted("receipt", "receipt"), RECEIPT_A, busy]))
    db_session.expire_all()
    assert doc.status == "queued" and _extractions(db_session, doc) == []
    doc = _run(db_session, doc, FakeClient([_sorted("receipt", "receipt"), RECEIPT_A, busy]), final_attempt=True)
    assert doc.status == "saved" and _outcomes(doc)[1] == (2, "failed", "receipt")


def test_an_answer_that_leaves_out_a_page_fails_the_file(db_session, make_doc):
    doc = _run(db_session, make_doc(_pdf(SHOP_A, SHOP_B)), FakeClient([_sorted("receipt")]))
    assert (doc.status, doc.status_reason) == ("failed", "The model could not process this document.")
    assert [u.stage for u in _usage(db_session, doc)] == ["classify"]


def test_a_single_page_file_has_no_page_report(db_session, make_doc):
    doc = _run(db_session, make_doc(_pdf(INVOICE_LINES)), FakeClient([{"type": "invoice", "reason": "x"}, _invoice_fields()]))
    assert doc.page_report is None
    assert _parts(db_session, doc) == [("invoice", [1])]


def test_review_items_go_with_their_extraction(db_session, make_doc):
    unsure = _receipt("Corner Pharmacy", 12.0, 0.4)
    doc = _run(db_session, make_doc(_pdf(SHOP_A)), FakeClient([{"type": "receipt", "reason": "x"}, unsure, unsure]))
    [ext] = _extractions(db_session, doc)
    assert db_session.scalars(select(ReviewItem)).one().extraction_id == ext.id
