from decimal import Decimal

import pytest

from evals.metrics import (
    FieldScore,
    field_match,
    line_item_f1,
    line_item_prf,
    plain_rows,
    score_document,
    summarize,
)


def test_amount_match_tolerance():
    assert field_match("amount", "100.00", Decimal("100.004"))
    assert field_match("amount", "100.00", 100.0)
    assert field_match("amount", "100.00", 100)
    assert field_match("amount", "2314.10", "2314.1")
    assert not field_match("amount", "100.00", "100.01")
    assert not field_match("amount", "100.00", "not a number")
    assert not field_match("amount", "100.00", True)


def test_string_match_ignores_case_and_spacing():
    assert field_match("str", "Acme  Corp.", "  acme corp")
    assert field_match("str", "Driftwood & Vane Design", "driftwood &   vane design,")
    assert not field_match("str", "Acme Corp", "Acme Corporation")
    assert field_match("currency", "CHF", "chf")
    assert not field_match("currency", "CHF", "EUR")


def test_date_match_iso():
    assert field_match("date", "2026-02-06", "2026-02-06")
    assert not field_match("date", "2026-02-06", "2026-06-02")
    assert not field_match("date", "2026-02-06", "6 February 2026")


def test_null_handling_and_other_kinds():
    assert field_match("str", None, None)
    assert not field_match("str", "x", None)
    assert not field_match("amount", None, "1.00")
    assert field_match("bool", False, False)
    assert not field_match("bool", False, True)
    assert field_match("int", 12, "12")
    assert not field_match("int", 12, 12.5)
    assert field_match("list_str", ["B Ltd", "A Inc."], ["a inc", "b ltd"])
    assert not field_match("list_str", ["A"], ["A", "B"])
    assert not field_match("list_str", ["A"], "A")
    with pytest.raises(ValueError):
        field_match("line_items", [], [])


def _rows(*items):
    return [{"description": d, "quantity": 1, "unit_price": a, "amount": a} for d, a in items]


def test_line_item_f1_one_wrong_row():
    expected = _rows(("Alpha widget", "10.00"), ("Beta gadget", "20.00"), ("Gamma gizmo", "30.00"), ("Delta device", "40.00"))
    actual = _rows(("Alpha widget", "10.00"), ("Beta gadget", "20.00"), ("Gamma gizmo", "30.00"), ("Delta device", "41.00"))
    p, r, f = line_item_prf(expected, actual)
    assert (p, r, f) == (0.75, 0.75, 0.75)
    assert line_item_f1(expected, actual) == 0.75


def test_line_item_f1_edges_and_shapes():
    assert line_item_f1([], []) == 1.0
    assert line_item_f1(_rows(("A thing", "1.00")), []) == 0.0
    assert line_item_f1([], _rows(("A thing", "1.00"))) == 0.0
    # stored per-cell shape, quantity as int in truth and string in the prediction
    stored = [{
        "description": {"value": "Data migration and verification", "confidence": 0.9},
        "quantity": {"value": "2.5", "confidence": 0.9},
        "unit_price": {"value": "925.64", "confidence": 0.9},
        "amount": {"value": "2314.10", "confidence": 0.9},
    }]
    truth = [{"description": "Data migration and verification", "quantity": 2.5, "unit_price": "925.64", "amount": "2314.10"}]
    assert plain_rows(stored)[0]["amount"] == "2314.10"
    assert line_item_f1(truth, stored) == 1.0
    qty_int = [{"description": "Staff training workshop", "quantity": 12, "unit_price": "5.00", "amount": "60.00"}]
    qty_str = [{"description": "Staff training workshop", "quantity": "12", "unit_price": "5.00", "amount": "60.00"}]
    assert line_item_f1(qty_int, qty_str) == 1.0
    # one-to-one: a single predicted row cannot satisfy two identical expected rows
    two = _rows(("Same", "5.00"), ("Same", "5.00"))
    assert line_item_prf(two, _rows(("Same", "5.00"))) == (1.0, 0.5, pytest.approx(2 / 3))
    assert plain_rows(None) == []


def _cell(value, conf=0.95, review=False, flags=()):
    return {"value": value, "confidence": conf, "evidence": "q", "flags": list(flags), "review": review}


INVOICE_TRUTH = {
    "vendor": "Acme", "customer": None, "invoice_number": "INV-1", "issue_date": "2026-01-01",
    "due_date": None, "currency": "USD", "subtotal": "10.00", "tax": "0.00", "total": "10.00",
    "line_items": [{"description": "Thing", "quantity": 1, "unit_price": "10.00", "amount": "10.00"}],
}


def test_failed_and_unsupported_docs_score_every_field_wrong():
    for status in ("failed", "unsupported"):
        s = score_document("invoice", INVOICE_TRUTH, None, status, 0.8)
        assert len(s.fields) == 11  # every schema field except line_items, even null-truth ones
        assert not any(f.correct or f.accepted for f in s.fields)
        assert s.line_item_f1 == 0.0
        assert s.status == status
    # extraction present but status unsupported is still all wrong
    ext = {"vendor": _cell("Acme")}
    s = score_document("invoice", INVOICE_TRUTH, ext, "unsupported", 0.8)
    assert not any(f.correct for f in s.fields)


def test_score_document_null_null_correct_but_excluded():
    ext = {n: _cell(INVOICE_TRUTH[n]) for n in INVOICE_TRUTH if n != "line_items"}
    ext["customer"] = _cell(None, conf=0.0)
    ext["total"] = _cell("11.00", review=True)
    ext["line_items"] = _cell([{c: _cell(v) for c, v in INVOICE_TRUTH["line_items"][0].items()}])
    s = score_document("invoice", INVOICE_TRUTH, ext, "needs_review", 0.8)
    by = {f.name: f for f in s.fields}
    assert by["customer"].correct and not by["customer"].accepted
    assert by["total"].correct is False and by["total"].review and not by["total"].accepted
    assert by["vendor"].correct and by["vendor"].accepted
    assert s.line_item_f1 == 1.0
    summ = summarize(s.fields)
    assert summ["total"] == 11 and summ["eligible"] == 7  # customer, due_date, discount and fees are null/null
    assert summ["correct"] == 10
    assert summ["accepted"] == 6 and summ["accepted_correct"] == 6
    assert summ["coverage"] == 6 / 7
    # no review key: fall back to confidence vs threshold
    ext2 = {"vendor": {"value": "Acme", "confidence": 0.5}}
    f = {f.name: f for f in score_document("invoice", INVOICE_TRUTH, ext2, "needs_review", 0.8).fields}["vendor"]
    assert f.review and not f.accepted


def _fs(correct, accepted=False, expected="x", actual="x", review=False):
    return FieldScore(
        name="f", kind="str", expected=expected, actual=actual, correct=correct, accepted=accepted,
        confidence=0.9, flags=[], review=review,
    )


def test_auto_accepted_precision_and_coverage():
    scores = [_fs(True, True) for _ in range(4)]
    scores.append(_fs(False, True, actual="y"))                       # accepted, wrong
    scores.append(_fs(True, False, review=True))                      # reviewed, right
    scores.append(_fs(False, False, actual="y", review=True))         # reviewed, wrong
    scores.append(_fs(False, False, actual=None, review=True))        # missing, reviewed
    scores.append(_fs(True, False, expected=None, actual=None))       # null/null
    s = summarize(scores)
    assert s["total"] == 9 and s["eligible"] == 8
    assert s["auto_accepted_precision"] == 4 / 5
    assert s["coverage"] == 5 / 8
    assert s["accuracy"] == 6 / 9
    assert s["review_adjusted_accuracy"] == 8 / 9  # a human fixes every reviewed field
    assert summarize([])["accuracy"] is None
    assert summarize([_fs(True)])["auto_accepted_precision"] is None


def test_leading_article_is_equivalent_on_both_sides():
    assert field_match("str", "the State of Delaware", "State of Delaware")
    assert field_match("str", "State of Delaware", "The State of Delaware")
    assert field_match("list_str", ["the Acme Corp", "A Beta LLC"], ["Acme Corp", "Beta LLC"])


def test_article_normalisation_does_not_merge_different_names():
    assert not field_match("str", "the State of Delaware", "State of New York")
    assert not field_match("str", "Theta Corp", "Corp")
    assert field_match("str", "Bank of the West", "bank of the west")
    assert not field_match("str", "Bank of the West", "Bank of West")


def test_details_summary_counts_the_labelled_details_that_were_kept():
    from evals.metrics import details_summary

    truth = {"other_details": [{"label": "Order", "value": "PO-1"}, {"label": "Card", "value": "ending in 0000"}]}
    fields = {"other_details": {"value": [
        {"label": "Order no.", "value": "po-1", "found": True}, {"label": "Note", "value": "77", "found": False}], "complete": False},
        "total": {"value": 77}}
    assert details_summary(truth, fields) == {"count": 2, "not_in_text": 1, "repeated": 1, "said_incomplete": True,
                                              "expected": 2, "expected_found": 1}
    assert details_summary({}, None) == {"count": 0, "not_in_text": 0, "repeated": 0, "said_incomplete": False,
                                         "expected": 0, "expected_found": 0}
