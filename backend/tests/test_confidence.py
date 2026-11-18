import copy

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
    out = score({"total": f(9999, "not in any text", 0.9)}, [], None, True)
    assert out["total"].confidence == pytest.approx(0.81)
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
    v = score({"line_items": F(value=rows, confidence=0.9, evidence=None)}, [], None, True)
    assert v["line_items"].confidence == pytest.approx(0.81)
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
        "subtotal": f(25, "20.00", 0.95),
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
    out = score({"total": f(1, "x", 0.9)}, [Issue("bad_amount", ["total"], "x")], None, True)
    assert out["total"].confidence == pytest.approx(0.6)
    assert out["total"].flags == ["bad_amount"]


def test_vision_below_cap_keeps_vision_value():
    out = score({"total": f(1, "x", 0.5)}, [Issue("bad_amount", ["total"], "x")], None, True)
    assert out["total"].confidence == pytest.approx(0.45)


def test_issue_naming_unknown_field_is_ignored():
    out = score({"total": f(1, "USD 1,234.50", 0.95)}, [Issue("x", ["ghost"], "x")], SOURCE, False)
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
