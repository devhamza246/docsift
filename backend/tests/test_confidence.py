import copy
import math

import pytest

from app.pipeline.confidence import Routing, ScoredField, route, score
from app.pipeline.validators import Issue
from app.schemas.registry import ExtractedField as F

SOURCE = """ACME Corp      Invoice INV-001
Issue date: 03/04/2026
Total due:   USD 1,234.50
Widget  2  x 10.00   20.00
"""

REQ = frozenset({"vendor", "total"})


def f(v, ev=None, c=0.9):
    return F(value=v, confidence=c, evidence=ev)


def sf(c, v="x", flags=None):
    return ScoredField(value=v, confidence=c, evidence="x", flags=flags or [])


# --- brief tests -------------------------------------------------------------


def test_grounded_evidence_keeps_confidence():
    # whitespace and case differ from the source: still grounded
    out = score({"total": f(1234.5, "total due: usd 1,234.50", 0.95)}, [], SOURCE, False)
    assert out["total"].confidence == pytest.approx(0.95)
    assert out["total"].flags == []


def test_ungrounded_evidence_caps_at_half():
    out = score({"total": f(9999, "Grand total EUR 9,999.00", 0.95)}, [], SOURCE, False)
    assert out["total"].confidence == pytest.approx(0.5)
    assert out["total"].flags == ["ungrounded"]


def test_vision_skips_grounding_and_applies_penalty():
    # quote is nowhere in any source text, but it does support the value: only the 0.85 multiplier applies
    out = score({"total": f(9999, "Grand total EUR 9,999.00", 0.9)}, [], None, True)
    assert out["total"].confidence == pytest.approx(0.765)
    assert "ungrounded" not in out["total"].flags


def test_issue_caps_touched_fields_only():
    fields = {
        "vendor": f("ACME Corp", "ACME Corp", 0.95),
        "subtotal": f(20, "20.00", 0.95),
        "total": f(1234.5, "USD 1,234.50", 0.95),
    }
    issues = [Issue("total_mismatch", ["subtotal", "total"], "x")]
    out = score(fields, issues, SOURCE, False)
    assert out["vendor"].confidence == pytest.approx(0.95)
    assert out["vendor"].flags == []
    assert out["subtotal"].confidence == pytest.approx(0.6)
    assert out["total"].confidence == pytest.approx(0.6)
    assert out["total"].flags == ["total_mismatch"]


def test_ambiguous_date_caps_at_half():
    fields = {"issue_date": f("2026-04-03", "03/04/2026", 0.99)}
    out = score(fields, [Issue("date_ambiguous", ["issue_date"], "x")], SOURCE, False)
    assert out["issue_date"].confidence == pytest.approx(0.5)
    assert out["issue_date"].flags == ["date_ambiguous"]


def test_route_needs_review_when_required_field_low():
    r = route({"vendor": sf(0.5), "total": sf(0.95)}, REQ, 0.8)
    assert r == Routing(status="needs_review", review_fields=["vendor"])


def test_route_saved_when_only_optional_low_and_lists_it():
    r = route({"vendor": sf(0.9), "notes": sf(0.3), "total": sf(0.95)}, REQ, 0.8)
    assert r.status == "saved"
    assert r.review_fields == ["notes"]


def test_route_threshold_boundary():
    r = route({"vendor": sf(0.8), "total": sf(0.8), "notes": sf(0.7999)}, REQ, 0.8)
    assert r.status == "saved"
    assert r.review_fields == ["notes"]


# --- grounding edge cases ----------------------------------------------------


def test_text_mode_missing_evidence_is_no_evidence():
    out = score({"vendor": f("ACME Corp", None, 0.95), "total": f(1, "   ", 0.95)}, [], SOURCE, False)
    for name in ("vendor", "total"):
        assert out[name].confidence == pytest.approx(0.5)
        assert out[name].flags == ["no_evidence"]


def test_short_evidence_is_not_grounding():
    # "20" appears in the source but is too short to prove anything
    out = score({"qty": f(20, " 20 ", 0.95)}, [], SOURCE, False)
    assert out["qty"].confidence == pytest.approx(0.5)
    assert out["qty"].flags == ["no_evidence"]


def test_non_string_evidence_does_not_raise():
    odd = {"total": F.model_construct(value=1, confidence=0.95, evidence=1234)}
    out = score(odd, [], SOURCE, False)
    assert out["total"].confidence == pytest.approx(0.5)
    assert out["total"].flags == ["no_evidence"]
    assert out["total"].evidence is None


def test_evidence_longer_than_source_is_not_grounded():
    # partial_ratio would align the short source inside the long quote; that is not grounding
    out = score({"vendor": f("ACME", "ACME Corp is a supplier of widgets", 0.95)}, [], "ACME Corp", False)
    assert out["vendor"].confidence == pytest.approx(0.5)
    assert out["vendor"].flags == ["ungrounded"]


def test_empty_source_text_is_ungrounded():
    out = score({"vendor": f("ACME", "ACME Corp", 0.95)}, [], "", False)
    assert out["vendor"].flags == ["ungrounded"]


def test_missing_or_out_of_range_confidence_is_clamped():
    odd = {
        "a": F.model_construct(value="ACME Corp", evidence="ACME Corp"),
        "b": F.model_construct(value="ACME Corp", confidence=1.7, evidence="ACME Corp"),
        "c": F.model_construct(value="ACME Corp", confidence=float("nan"), evidence="ACME Corp"),
        "d": F.model_construct(value="ACME Corp", confidence="high", evidence="ACME Corp"),
    }
    out = score(odd, [], SOURCE, False)
    assert out["a"].confidence == 0.0
    assert out["b"].confidence == 1.0
    assert out["c"].confidence == 0.0
    assert out["d"].confidence == 0.0


# --- null fields -------------------------------------------------------------


def test_null_field_keeps_confidence_without_grounding_penalty():
    out = score({"notes": f(None, None, 0.7), "po": f(None, "nowhere", 0.0)}, [], SOURCE, False)
    assert out["notes"].confidence == pytest.approx(0.7)
    assert out["notes"].flags == []
    assert out["po"].flags == []
    # vision multiplier does not apply to absent fields either
    assert score({"notes": f(None, None, 0.7)}, [], None, True)["notes"].confidence == pytest.approx(0.7)


def test_route_absent_optional_never_reviewed_absent_required_is():
    scored = {
        "vendor": sf(0.0, v=None),
        "notes": sf(0.0, v=None),
        "total": sf(0.95),
    }
    r = route(scored, REQ, 0.8)
    assert r == Routing(status="needs_review", review_fields=["vendor"])


def test_route_required_field_missing_from_dict_is_reviewed():
    r = route({"vendor": sf(0.95)}, REQ, 0.8)
    assert r == Routing(status="needs_review", review_fields=["total"])


# --- line items --------------------------------------------------------------


def test_line_items_confidence_is_min_over_cells():
    rows = [
        {"description": f("Widget", "Widget", 0.95), "amount": f(20, "20.00", 0.9)},
        {"description": f("Gadget", "Gadget deluxe", 0.95), "amount": f(None, None, 0.0)},
    ]
    fields = {"line_items": F(value=rows, confidence=0.9, evidence=None)}
    out = score(fields, [], SOURCE, False)
    assert out["line_items"].confidence == pytest.approx(0.5)
    assert out["line_items"].flags == ["ungrounded"]


def test_line_items_field_confidence_used_when_lower():
    rows = [{"description": f("Widget", "Widget", 0.95)}]
    out = score({"line_items": F(value=rows, confidence=0.7, evidence=None)}, [], SOURCE, False)
    assert out["line_items"].confidence == pytest.approx(0.7)


def test_line_items_flags_are_union_and_vision_applies():
    rows = [
        {"description": f("Widget", None, 0.95), "amount": f(20, "nope nope", 0.95)},
    ]
    out = score({"line_items": F(value=rows, confidence=0.95, evidence=None)}, [], SOURCE, False)
    assert sorted(out["line_items"].flags) == ["no_evidence", "ungrounded"]
    vrows = [{"description": f("Widget", "Widget", 0.95), "amount": f(20, "nope 20.00", 0.95)}]
    v = score({"line_items": F(value=vrows, confidence=0.9, evidence=None)}, [], None, True)
    assert v["line_items"].confidence == pytest.approx(0.765)
    assert v["line_items"].flags == []


def test_malformed_line_item_row_is_capped():
    rows = [{"description": f("Widget", "Widget", 0.95)}, "garbage"]
    out = score({"line_items": F(value=rows, confidence=0.95, evidence=None)}, [], None, True)
    assert out["line_items"].confidence == pytest.approx(0.5)
    assert out["line_items"].flags == ["malformed_row"]


def test_empty_line_items_are_absent():
    out = score({"line_items": F(value=[], confidence=0.0, evidence=None)}, [], SOURCE, False)
    assert out["line_items"].flags == []
    r = route(out, frozenset(), 0.8)
    assert r == Routing(status="saved", review_fields=[])


def test_line_items_mismatch_caps_both_and_blocks():
    rows = [{"amount": f(20, "20.00", 0.95)}]
    fields = {
        "subtotal": f(20, "20.00", 0.95),
        "line_items": F(value=rows, confidence=0.95, evidence=None),
        "total": f(1234.5, "USD 1,234.50", 0.95),
    }
    issues = [Issue("line_items_mismatch", ["line_items", "subtotal"], "x")]
    out = score(fields, issues, SOURCE, False)
    assert out["line_items"].confidence == pytest.approx(0.6)
    assert out["subtotal"].confidence == pytest.approx(0.6)
    r = route(out, frozenset({"total"}), 0.5, issues)
    assert r.status == "needs_review"


# --- cap combination ---------------------------------------------------------


def test_multiple_caps_take_minimum():
    fields = {"issue_date": f("2026-04-03", "Due 31/12/1999", 0.99)}
    issues = [Issue("bad_date", ["issue_date"], "x"), Issue("date_ambiguous", ["issue_date"], "x")]
    out = score(fields, issues, SOURCE, False)
    assert out["issue_date"].confidence == pytest.approx(0.5)
    assert sorted(out["issue_date"].flags) == ["bad_date", "date_ambiguous", "ungrounded"]
    # issue cap below the vision-scaled value
    out = score({"total": f(1, "Total 1.00", 0.9)}, [Issue("bad_amount", ["total"], "x")], None, True)
    assert out["total"].confidence == pytest.approx(0.6)
    assert out["total"].flags == ["bad_amount"]


def test_vision_below_cap_keeps_vision_value():
    out = score({"total": f(1, "Total 1.00", 0.5)}, [Issue("bad_amount", ["total"], "x")], None, True)
    assert out["total"].confidence == pytest.approx(0.425)


def test_issue_naming_unknown_field_is_ignored():
    out = score({"total": f(1234.5, "USD 1,234.50", 0.95)}, [Issue("x", ["ghost"], "x")], SOURCE, False)
    assert set(out) == {"total"}
    assert out["total"].confidence == pytest.approx(0.95)


# --- routing on issues -------------------------------------------------------


@pytest.mark.parametrize("code", ["total_mismatch", "missing_required", "line_items_mismatch"])
def test_route_blocking_issue_forces_review(code):
    scored = {"vendor": sf(0.95), "total": sf(0.95)}
    assert route(scored, REQ, 0.8, [Issue(code, ["tax"], "x")]).status == "needs_review"
    # the same code carried only as a flag also blocks
    scored = {"vendor": sf(0.95), "total": sf(0.95), "tax": sf(0.9, flags=[code])}
    assert route(scored, REQ, 0.8).status == "needs_review"


def test_route_non_blocking_issue_on_optional_stays_saved():
    scored = {"vendor": sf(0.95), "total": sf(0.95), "due_date": sf(0.6, flags=["date_order"])}
    r = route(scored, REQ, 0.8, [Issue("date_order", ["due_date"], "x")])
    assert r == Routing(status="saved", review_fields=["due_date"])


def test_review_fields_follow_dict_order():
    scored = {"total": sf(0.1), "notes": sf(0.1), "vendor": sf(0.1)}
    assert route(scored, REQ, 0.8).review_fields == ["total", "notes", "vendor"]


# --- purity ------------------------------------------------------------------


def test_inputs_not_mutated():
    rows = [{"description": f("Widget", "Widget", 0.95)}]
    fields = {
        "vendor": f("ACME Corp", "ACME Corp", 0.95),
        "line_items": F(value=rows, confidence=0.95, evidence=None),
    }
    issues = [Issue("total_mismatch", ["vendor"], "x")]
    before_f, before_i = copy.deepcopy(fields), copy.deepcopy(issues)
    out = score(fields, issues, SOURCE, False)
    assert fields == before_f and issues == before_i
    out["line_items"].value[0]["description"] = "changed"
    assert fields == before_f
    snapshot = copy.deepcopy(out)
    route(out, REQ, 0.8, issues)
    assert out == snapshot and issues == before_i


def test_score_is_deterministic():
    fields = {"vendor": f("ACME Corp", "ACME Corp", 0.95), "total": f(1, "zzz", 0.95)}
    assert score(fields, [], SOURCE, False) == score(fields, [], SOURCE, False)


def test_route_unusable_threshold_fails_closed():
    r = route({"vendor": sf(0.99), "total": sf(0.99)}, REQ, float("nan"))
    assert r == Routing(status="needs_review", review_fields=["vendor", "total"])


# --- fix round 1: digit-exact grounding ---------------------------------------


def test_near_miss_numeric_evidence_is_ungrounded():
    # partial_ratio ~92 for 1,234.50 vs 1,284.50: fuzzy alone would accept it
    out = score({"total": f(1284.5, "usd 1,284.50", 0.95)}, [], SOURCE, False)
    assert out["total"].confidence == pytest.approx(0.5)
    assert out["total"].flags == ["ungrounded"]


def test_fuzzy_words_still_tolerated_when_digits_exact():
    out = score({"total": f(1234.5, "Totl due: USD 1,234.50", 0.95)}, [], SOURCE, False)
    assert out["total"].flags == []


def test_digit_token_needs_boundaries():
    # "234.50" is inside "1,234.50" but as a different number
    out = score({"total": f(234.5, "USD 234.50", 0.95)}, [], "Total due: USD 1234.50", False)
    assert out["total"].flags == ["ungrounded"]


# --- fix round 1: value in evidence -------------------------------------------

KINDS = {
    "vendor": "str",
    "invoice_number": "str",
    "issue_date": "date",
    "currency": "currency",
    "total": "amount",
    "qty": "int",
    "parties": "list_str",
    "auto_renew": "bool",
    "line_items": "line_items",
}


def test_value_contradicting_its_quote_is_capped():
    out = score({"total": f(9999, "Total due:   USD 1,234.50", 0.95)}, [], SOURCE, False, KINDS)
    assert out["total"].confidence == pytest.approx(0.5)
    assert out["total"].flags == ["value_not_in_evidence"]
    # inferred kind (no kinds passed) catches it too
    assert score({"total": f(9999.0, "USD 1,234.50", 0.95)}, [], SOURCE, False)["total"].flags == [
        "value_not_in_evidence"
    ]


@pytest.mark.parametrize(
    "name,value,ev",
    [
        ("total", 1234.5, "USD 1,234.50"),
        ("total", "1234.50", "Total due: USD 1,234.50"),
        ("issue_date", "2026-04-03", "Issue date: 03/04/2026"),
        ("issue_date", "2026-03-04", "Issue date: 03/04/2026"),
        ("vendor", "ACME Corp", "ACME Corp      Invoice"),
        ("vendor", "INV", "Invoice INV-001"),
        ("invoice_number", "INV-001", "Invoice INV-001"),
        ("currency", "USD", "USD 1,234.50"),
        ("qty", 2, "Widget  2  x 10.00"),
    ],
)
def test_matching_quote_is_not_penalised(name, value, ev):
    out = score({name: f(value, ev, 0.95)}, [], SOURCE, False, KINDS)
    assert out[name].flags == []
    assert out[name].confidence == pytest.approx(0.95)


@pytest.mark.parametrize(
    "name,value,ev",
    [
        ("issue_date", "2026-05-03", "Issue date: 03/04/2026"),
        ("issue_date", "not a date", "Issue date: 03/04/2026"),
        ("vendor", "Globex Ltd", "ACME Corp      Invoice"),
        ("vendor", "INX", "Invoice INV-001"),
        ("invoice_number", "INV-007", "Invoice INV-001"),
        ("currency", "EUR", "USD 1,234.50"),
        ("qty", 3, "Widget  2  x 10.00"),
    ],
)
def test_mismatching_quote_is_penalised(name, value, ev):
    out = score({name: f(value, ev, 0.95)}, [], SOURCE, False, KINDS)
    assert out[name].flags == ["value_not_in_evidence"]
    assert out[name].confidence == pytest.approx(0.5)


def test_european_amount_quote_passes():
    src = "Gesamtbetrag 1.234,56 EUR"
    out = score({"total": f(1234.56, "1.234,56 EUR", 0.95)}, [], src, False, KINDS)
    assert out["total"].flags == []


def test_space_grouped_and_negative_amounts():
    src = "Total 1 234,50 EUR  Credit (12.50)"
    assert score({"total": f(1234.5, "Total 1 234,50 EUR", 0.95)}, [], src, False, KINDS)["total"].flags == []
    assert score({"total": f(-12.5, "Credit (12.50)", 0.95)}, [], src, False, KINDS)["total"].flags == []
    assert score({"total": f(12.5, "Credit (12.50)", 0.95)}, [], src, False, KINDS)["total"].flags == [
        "value_not_in_evidence"
    ]


def test_textual_date_quote_passes():
    src = "Effective 31 March 2026"
    out = score({"issue_date": f("2026-03-31", "31 March 2026", 0.95)}, [], src, False, KINDS)
    assert out["issue_date"].flags == []


def test_currency_symbol_must_fit_code():
    src = "Total €120.00 and $5"
    assert score({"currency": f("EUR", "€120.00", 0.95)}, [], src, False, KINDS)["currency"].flags == []
    assert score({"currency": f("USD", "€120.00", 0.95)}, [], src, False, KINDS)["currency"].flags == [
        "value_not_in_evidence"
    ]


def test_list_str_items_must_appear_and_bool_skipped():
    src = "Agreement between ACME Corp and Globex Ltd. Auto-renews yearly."
    ok = score({"parties": f(["ACME Corp", "Globex Ltd"], "between ACME Corp and Globex Ltd", 0.95)}, [], src, False, KINDS)
    assert ok["parties"].flags == []
    bad = score({"parties": f(["ACME Corp", "Initech"], "between ACME Corp and Globex Ltd", 0.95)}, [], src, False, KINDS)
    assert bad["parties"].flags == ["value_not_in_evidence"]
    assert score({"auto_renew": f(True, "Auto-renews yearly", 0.95)}, [], src, False, KINDS)["auto_renew"].flags == []


def test_line_item_cell_value_checks():
    good = [{"description": f("Widget", "Widget", 0.95), "quantity": f(2, "Widget  2", 0.95),
             "amount": f(20, "20.00", 0.95)}]
    out = score({"line_items": F(value=good, confidence=0.95, evidence=None)}, [], SOURCE, False, KINDS)
    assert out["line_items"].flags == []
    assert out["line_items"].confidence == pytest.approx(0.95)
    bad = [{"description": f("Widget", "Widget", 0.95), "amount": f(25, "20.00", 0.95)}]
    out = score({"line_items": F(value=bad, confidence=0.95, evidence=None)}, [], SOURCE, False, KINDS)
    assert out["line_items"].flags == ["value_not_in_evidence"]
    assert out["line_items"].confidence == pytest.approx(0.5)
    # vision: same value check, no grounding
    out = score({"line_items": F(value=bad, confidence=0.95, evidence=None)}, [], None, True, KINDS)
    assert out["line_items"].flags == ["value_not_in_evidence"]


def test_kinds_line_items_always_use_line_scorer():
    raw_cells = [{"description": "Widget", "amount": None}]
    out = score({"line_items": F.model_construct(value=raw_cells, confidence=0.95, evidence=None)}, [], SOURCE, False, KINDS)
    assert out["line_items"].flags == ["malformed_row"]
    assert out["line_items"].confidence == pytest.approx(0.5)
    out = score({"line_items": F.model_construct(value="Widget 20.00", confidence=0.95, evidence="Widget")}, [], SOURCE, False, KINDS)
    assert out["line_items"].flags == ["malformed_row"]


def test_vision_value_check_applies():
    out = score({"total": f(9999, "USD 1,234.50", 0.95)}, [], None, True, KINDS)
    assert out["total"].flags == ["value_not_in_evidence"]
    assert out["total"].confidence == pytest.approx(0.5)


# --- fix round 1: vision strictness and routing --------------------------------


def _vision_doc(c):
    fields = {"vendor": f("ACME Corp", "ACME Corp", c), "total": f(1234.5, "USD 1,234.50", c)}
    return route(score(fields, [], None, True, KINDS), REQ, 0.8)


def test_vision_needs_095_self_score_to_save():
    assert _vision_doc(0.95) == Routing(status="saved", review_fields=[])
    r = _vision_doc(0.90)
    assert r.status == "needs_review"
    assert r.review_fields == ["vendor", "total"]


def test_computed_boundary_is_accepted():
    out = score({"vendor": f("ACME Corp", "ACME Corp", 0.9), "total": f(1234.5, "USD 1,234.50", 0.9)}, [], None, True)
    t = out["vendor"].confidence
    assert route(out, REQ, t).status == "saved"
    assert route(out, REQ, math.nextafter(t, 1)).status == "needs_review"


@pytest.mark.parametrize(
    "code",
    ["bad_amount", "bad_date", "bad_currency", "date_order", "date_ambiguous", "total_mismatch",
     "line_items_mismatch", "missing_required"],
)
def test_required_field_with_issue_flag_blocks_even_at_low_threshold(code):
    scored = {"vendor": sf(0.95), "total": sf(0.6, flags=[code])}
    assert route(scored, REQ, 0.5).status == "needs_review"
    # the same flag on an optional field, above a low threshold, does not block (unless a blocking code)
    scored = {"vendor": sf(0.95), "total": sf(0.95), "due_date": sf(0.6, flags=[code])}
    expected = "needs_review" if code in ("total_mismatch", "line_items_mismatch", "missing_required") else "saved"
    assert route(scored, REQ, 0.5).status == expected


def test_scoring_is_fast():
    import time

    rows = [{"description": f(f"Item {i}", f"Item {i}", 0.95), "amount": f(10.0, "10.00", 0.95)} for i in range(200)]
    src = SOURCE + "\n".join(f"Item {i} 10.00" for i in range(200))
    t0 = time.perf_counter()
    score({"line_items": F(value=rows, confidence=0.95, evidence=None)}, [], src, False, KINDS)
    assert time.perf_counter() - t0 < 1.0


# --- fix round 2: separator-aware digit boundaries -----------------------------


def test_fragment_of_larger_number_is_ungrounded():
    src = "Total due: USD 1,234.50"
    out = score({"total": f(234.5, "234.50", 0.95)}, [], src, False, KINDS)
    assert out["total"].flags == ["ungrounded"]
    assert out["total"].confidence == pytest.approx(0.5)
    assert score({"total": f(1234.5, "1,234.50", 0.95)}, [], src, False, KINDS)["total"].flags == []


@pytest.mark.parametrize(
    "src,quote",
    [
        ("Total 1.234,50 EUR", "234,50"),  # European thousands
        ("Total 1 234,50 EUR", "234,50"),  # space-grouped thousands
        ("Total 1 234,50 EUR", "234,50"),  # NBSP thousands
        ("Total 1'234.50 CHF", "234.50"),  # Swiss apostrophe
        ("Total 1,234.50", "1,234"),  # truncated decimals
    ],
)
def test_fragment_variants_are_ungrounded(src, quote):
    out = score({"total": f(234.5, quote, 0.95)}, [], src, False)
    assert "ungrounded" in out["total"].flags


def test_table_row_numbers_still_ground():
    src = "Widget 2 10.00 20.00\nGadget 1 5.00 5.00"
    rows = [{"description": f("Widget", "Widget", 0.95), "quantity": f(2, "Widget 2", 0.95),
             "unit_price": f(10, "10.00", 0.95), "amount": f(20, "20.00", 0.95)}]
    out = score({"line_items": F(value=rows, confidence=0.95, evidence=None)}, [], src, False, KINDS)
    assert out["line_items"].flags == []


@pytest.mark.parametrize(
    "value,quote,ok",
    [
        (50, "USD 1,234.50", False),
        (3, "3.5", False),
        (5, "3.5", False),
        (14, "Qty: 14", True),
        (1000, "Qty 1,000", True),
    ],
)
def test_int_value_needs_whole_number(value, quote, ok):
    out = score({"qty": f(value, quote, 0.95)}, [], None, True, KINDS)
    assert (out["qty"].flags == []) is ok
    if not ok:
        assert out["qty"].flags == ["value_not_in_evidence"]


# --- fix round 2: vision needs a quote ----------------------------------------


@pytest.mark.parametrize("ev", [None, "", "   ", "12"])
def test_vision_present_value_without_quote_is_no_evidence(ev):
    out = score({"total": f(9999, ev, 0.99)}, [], None, True, KINDS)
    assert out["total"].flags == ["no_evidence"]
    assert out["total"].confidence == pytest.approx(0.5)
    assert route(out, frozenset({"total"}), 0.8).status == "needs_review"


def test_vision_line_item_cell_without_quote_is_no_evidence():
    rows = [{"description": f("Widget", "Widget", 0.99), "amount": f(20, "  ", 0.99)}]
    out = score({"line_items": F(value=rows, confidence=0.99, evidence=None)}, [], None, True, KINDS)
    assert out["line_items"].flags == ["no_evidence"]
    assert out["line_items"].confidence == pytest.approx(0.5)


def test_vision_null_value_without_quote_is_still_absent():
    out = score({"total": f(None, None, 0.0)}, [], None, True, KINDS)
    assert out["total"].flags == []


# --- fix round 2: currency and dates ------------------------------------------


@pytest.mark.parametrize(
    "code,quote,ok",
    [
        ("EUR", "Europe Ltd", False),
        ("USD", "paid in usdc", False),
        ("USD", "USD1,234.50", True),
        ("USD", "Total (USD)", True),
        ("INR", "₹ 5,000", True),
        ("USD", "₹ 5,000", False),
        ("GBP", "£12", True),
        ("EUR", "$12", False),
    ],
)
def test_currency_word_boundaries_and_symbols(code, quote, ok):
    out = score({"currency": f(code, quote, 0.95)}, [], None, True, KINDS)
    assert (out["currency"].flags == []) is ok


@pytest.mark.parametrize(
    "quote,iso",
    [
        ("Mar. 3, 2026", "2026-03-03"),
        ("3rd March 2026", "2026-03-03"),
        ("2026/03/03", "2026-03-03"),
        ("3-Mar-2026", "2026-03-03"),
        ("03-Mar-2026", "2026-03-03"),
        ("Sept 3, 2026", "2026-09-03"),
        ("Sep 3 2026", "2026-09-03"),
        ("Date: Sep 3 2026", "2026-09-03"),
    ],
)
def test_more_date_quotes_pass(quote, iso):
    out = score({"issue_date": f(iso, quote, 0.95)}, [], quote, False, KINDS)
    assert out["issue_date"].flags == []
    wrong = score({"issue_date": f(iso[:-1] + "4", quote, 0.95)}, [], quote, False, KINDS)
    assert wrong["issue_date"].flags == ["value_not_in_evidence"]


def test_public_line_kinds_alias():
    from app.schemas import registry

    assert registry.LINE_KINDS is registry._LINE_KINDS


# ---- vision ambiguous dates (I5) ----------------------------------------------


def _vision_date(value, evidence, c=0.99):
    return score({"issue_date": f(value, evidence, c)}, [], None, True, kinds={"issue_date": "date"})["issue_date"]


def test_vision_iso_evidence_for_ambiguous_date_is_capped_and_not_saved():
    # printed "03/04/2026", but the model quotes its own ISO normalisation
    out = score({"issue_date": f("2026-04-03", "2026-04-03", 0.99)}, [], None, True, kinds={"issue_date": "date"})
    sfld = out["issue_date"]
    assert sfld.confidence == pytest.approx(0.5) and "date_ambiguous" in sfld.flags
    r = route(out, frozenset({"issue_date"}), 0.8)
    assert r.status == "needs_review" and r.review_fields == ["issue_date"]


def test_vision_numeric_ambiguous_evidence_is_capped():
    assert _vision_date("2026-04-03", "Date 03/04/2026").confidence == pytest.approx(0.5)


@pytest.mark.parametrize("value,evidence", [
    ("2026-04-03", "3 April 2026"),
    ("2026-04-03", "April 3, 2026"),
    ("2026-04-13", "13/04/2026"),
    ("2026-04-13", "2026-04-13"),
    ("2026-04-04", "04/04/2026"),
])
def test_vision_unambiguous_dates_are_not_capped(value, evidence):
    out = _vision_date(value, evidence)
    assert "date_ambiguous" not in out.flags and out.confidence == pytest.approx(0.99 * 0.85)


def test_text_mode_date_behaviour_unchanged():
    src = "Date: 2026-04-03"
    out = score({"issue_date": f("2026-04-03", "2026-04-03", 0.99)}, [], src, False, kinds={"issue_date": "date"})
    assert "date_ambiguous" not in out["issue_date"].flags


# ---- blocking issue fields always reach review (M1) ----------------------------


def test_blocking_issue_fields_are_added_to_review_even_at_low_threshold():
    scored = {"total": sf(0.9, "10"), "subtotal": sf(0.9, "5"), "tax": sf(0.9, "1"), "vendor": sf(0.9, "A")}
    issue = Issue("total_mismatch", ["subtotal", "tax", "total"], "x")
    r = route(scored, frozenset({"vendor", "total"}), 0.1, [issue])
    assert r.status == "needs_review"
    assert {"subtotal", "tax", "total"} <= set(r.review_fields) and "vendor" not in r.review_fields
    assert len(r.review_fields) == len(set(r.review_fields))


def test_non_blocking_issue_does_not_force_review_fields():
    r = route({"total": sf(0.9, "10")}, frozenset({"total"}), 0.1, [Issue("date_order", ["total"], "x")])
    assert r.review_fields == [] and r.status == "saved"


@pytest.mark.parametrize("value, evidence, ok", [
    (8000, "Less: 1.00 Discount: 7999.00", True),  # several, added up
    (7999, "Less: 1.00 Discount: 7999.00", True),  # one of them
    (125, "Loyalty -125.00 | Rebate -30.00", False),  # one of the lines is forgotten
    (155, "Loyalty -125.00 | Rebate -30.00", True),
    (25, "Discount -25.00", True),
    (8001, "Less: 1.00 Discount: 7999.00", False),
    (5, "Discount", False),
    (30, "Member 10% -20.00 | Coupon SAVE50 -10.00", True),
    (10, "Member 10% -20.00", False),  # a percentage is not an amount
    (50, "Coupon SAVE50 -10.00", False),  # nor is a part of a code
    (True, "Discount 1.00", False),
])
def test_an_amount_sum_may_add_up_the_amounts_of_its_quote(value, evidence, ok):
    fields = {"discount": F(value=value, confidence=1.0, evidence=evidence)}
    flags = score(fields, [], None, True, kinds={"discount": "amount_sum"})["discount"].flags
    assert ("value_not_in_evidence" not in flags) is ok


@pytest.mark.parametrize("evidence, ok", [
    ("Loyalty -20.00 | Rebate -5.00", True), ("Loyalty -20.00 | ", False), ("Loyalty -20.00 | Voucher -5.00", False),
])
def test_the_lines_of_a_sum_may_stand_apart_in_the_document(evidence, ok):
    text = "Subtotal 100.00\nLoyalty -20.00\nShipping 7.00\nRebate -5.00\nTotal 82.00"
    fields = {"discount": F(value=25, confidence=1.0, evidence=evidence)}
    flags = score(fields, [], text, False, kinds={"discount": "amount_sum"})["discount"].flags
    assert (flags == []) is ok


def test_a_plain_amount_is_never_a_sum():
    fields = {"total": F(value=110, confidence=1.0, evidence="Subtotal 100.00 Tax 10.00")}
    assert "value_not_in_evidence" in score(fields, [], None, True, kinds={"total": "amount"})["total"].flags
