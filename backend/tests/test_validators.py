from datetime import date
from decimal import Decimal

import pytest

from app.pipeline.validators import parse_amount, parse_date, run_validators
from app.schemas.registry import ExtractedField as F


def f(v, ev=None, c=0.9):
    return F(value=v, confidence=c, evidence=ev)


def invoice(**over):
    d = {
        "vendor": f("Acme"),
        "invoice_number": f("INV-1"),
        "issue_date": f("2026-03-31", "31.03.2026"),
        "due_date": f("2026-04-30", "30.04.2026"),
        "currency": f("USD"),
        "subtotal": f(100),
        "tax": f(10),
        "total": f(110),
        "line_items": f([{"amount": f(60)}, {"amount": f(40)}]),
    }
    d.update(over)
    return d


def codes(issues):
    return [i.code for i in issues]


def test_parse_amount_formats():
    for s in ["1.234,56", "1,234.56", "$1 234.56", "1 234,56", "€1.234,56"]:
        assert parse_amount(s) == Decimal("1234.56")
    assert parse_amount(12.5) == Decimal("12.5")
    assert parse_amount(7) == Decimal("7")
    assert parse_amount(Decimal("3.10")) == Decimal("3.10")
    assert parse_amount("1,234,567") == Decimal("1234567")
    with pytest.raises(ValueError):
        parse_amount("abc")


def test_ambiguous_date_flagged():
    assert parse_date("03/04/2026") == (date(2026, 4, 3), True)
    assert parse_date("03/04/2026", day_first=False) == (date(2026, 3, 4), False)
    assert parse_date("31.12.2026") == (date(2026, 12, 31), False)
    assert parse_date("2026-03-04") == (date(2026, 3, 4), False)
    assert parse_date("05/05/2026")[1] is False
    with pytest.raises(ValueError):
        parse_date("nope")


def test_total_mismatch_flags_total_subtotal_tax():
    iss = run_validators("invoice", invoice(total=f(125)))
    m = [i for i in iss if i.code == "total_mismatch"]
    assert len(m) == 1 and set(m[0].fields) == {"subtotal", "tax", "total"}


def test_total_skipped_when_tax_missing():
    assert "total_mismatch" not in codes(run_validators("invoice", invoice(tax=f(None))))


def test_line_items_mismatch_flags_line_items_and_subtotal():
    li = f([{"amount": f(60)}, {"amount": f(30)}])
    iss = run_validators("invoice", invoice(line_items=li))
    m = [i for i in iss if i.code == "line_items_mismatch"]
    assert len(m) == 1 and m[0].fields == ["line_items", "subtotal"]


def test_missing_required_flags_field():
    iss = run_validators("invoice", invoice(vendor=f(None), invoice_number=f("")))
    assert sorted(i.fields[0] for i in iss if i.code == "missing_required") == ["invoice_number", "vendor"]


def test_due_before_issue_flagged():
    iss = run_validators("invoice", invoice(due_date=f("2026-03-01", "01.03.2026")))
    assert "date_order" in codes(iss)


def test_bad_currency_flagged():
    assert "bad_currency" in codes(run_validators("invoice", invoice(currency=f("ZZZ"))))


def test_bad_date_flagged():
    assert "bad_date" in codes(run_validators("invoice", invoice(issue_date=f("2026-13-45"))))
    assert "bad_date" in codes(run_validators("invoice", invoice(issue_date=f("1850-01-01"))))


def test_date_ambiguous_from_evidence():
    iss = run_validators("invoice", invoice(issue_date=f("2026-04-03", "03/04/2026")))
    assert "date_ambiguous" in codes(iss)


def test_bad_amount_never_raises():
    iss = run_validators("invoice", invoice(total=f("garbage")))
    assert any(i.code == "bad_amount" and i.fields == ["total"] for i in iss)
    assert "total_mismatch" not in codes(iss)


def test_none_everywhere_tolerated():
    from app.schemas.registry import parse_fields

    iss = run_validators("receipt", parse_fields("receipt", {}))
    assert set(codes(iss)) == {"missing_required"}


def test_clean_invoice_has_no_issues():
    assert run_validators("invoice", invoice()) == []


@pytest.mark.parametrize("ev,expected", [
    ("2010-03-04", False), ("Issued 2026-03-04", False), ("31.12.2026", False),
    ("12/12/2026", False), ("03/04/2026", True),
])
def test_date_ambiguity_evidence_cases(ev, expected):
    iss = run_validators("invoice", invoice(issue_date=f("2026-03-04", ev)))
    assert ("date_ambiguous" in codes(iss)) is expected


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), Decimal("NaN"), "NaN", "Infinity"])
def test_non_finite_amounts_are_bad_amount(bad):
    with pytest.raises(ValueError):
        parse_amount(bad)
    for name in ("subtotal", "tax", "total"):
        iss = run_validators("invoice", invoice(**{name: f(bad)}))
        assert any(i.code == "bad_amount" and i.fields == [name] for i in iss)
    li = f([{"amount": f(bad)}])
    assert "bad_amount" in codes(run_validators("invoice", invoice(line_items=li)))


def test_lone_separator_is_thousands():
    assert parse_amount("1.234") == Decimal(1234)
    assert parse_amount("1,234") == Decimal(1234)


def test_amount_signs_and_garbage():
    assert parse_amount("(1,234.56)") == Decimal("-1234.56")
    assert parse_amount("-1.234,56") == Decimal("-1234.56")
    assert parse_amount("12-") == Decimal(-12)
    for s in ["1-5", "", "   "]:
        with pytest.raises(ValueError):
            parse_amount(s)


def test_tolerance_boundaries():
    assert "total_mismatch" not in codes(run_validators("invoice", invoice(total=f("110.01"))))
    assert "total_mismatch" in codes(run_validators("invoice", invoice(total=f("110.02"))))
    ok = f([{"amount": f("60.01")}, {"amount": f(40)}])
    bad = f([{"amount": f("60.02")}, {"amount": f(40)}])
    assert "line_items_mismatch" not in codes(run_validators("invoice", invoice(line_items=ok)))
    assert "line_items_mismatch" in codes(run_validators("invoice", invoice(line_items=bad)))


def test_raw_line_cells_tolerated():
    li = f([{"amount": 60}, {"amount": 40}])
    assert run_validators("invoice", invoice(line_items=li)) == []


def test_wrong_typed_values_do_not_raise():
    iss = run_validators("invoice", invoice(
        total=f({"a": 1}), subtotal=f(True), issue_date=f({"d": 1}), currency=f(True)))
    c = codes(iss)
    assert "bad_amount" in c and "bad_date" in c and "bad_currency" in c


@pytest.mark.parametrize(
    "text",
    [
        "Mar. 3, 2026",
        "3rd March 2026",
        "2026/03/03",
        "3-Mar-2026",
        "03-Mar-2026",
        "Issued on Mar. 3, 2026.",
        "3 March 2026",
        "March 3, 2026",
    ],
)
def test_parse_date_textual_and_slash_ymd_formats(text):
    assert parse_date(text) == (date(2026, 3, 3), False)


@pytest.mark.parametrize("text", ["Sept 3, 2026", "Sep 3 2026", "3 Sept 2026", "September 3rd, 2026"])
def test_parse_date_september_spellings(text):
    assert parse_date(text) == (date(2026, 9, 3), False)


def test_parse_date_textual_rejects_non_months_and_bad_days():
    with pytest.raises(ValueError):
        parse_date("Invoice 3 2026")
    with pytest.raises(ValueError):
        parse_date("31 Feb 2026")


def test_parse_date_numeric_ambiguity_unchanged():
    assert parse_date("03/04/2026") == (date(2026, 4, 3), True)
    assert parse_date("03/04/2026", day_first=True) == (date(2026, 4, 3), False)
    assert parse_date("2026/03/04") == (date(2026, 3, 4), False)


# ---- line_item_math (M2) -------------------------------------------------------


def _row(q, u, a):
    return {"description": f("Widget"), "quantity": f(q), "unit_price": f(u), "amount": f(a)}


def _math(rows):
    iss = run_validators("invoice", invoice(line_items=f(rows), subtotal=f(None), tax=f(None), total=f(None)))
    return [i for i in iss if i.code == "line_item_math"]


def test_line_item_math_clean_row_passes():
    assert _math([_row(2, "50.00", "100.00"), _row("3", "1.25", "3.75")]) == []


def test_line_item_math_misread_quantity_flags_the_document_field():
    [issue] = _math([_row(2, "50.00", "100.00"), _row(3, "10.00", "45.00")])
    assert issue.fields == ["line_items"] and "2" in issue.message  # row 2, 1-based


def test_line_item_math_swapped_columns_with_wrong_amount_flagged():
    # unit price read as the quantity column and vice versa leaves the product unchanged,
    # so the check catches the common variant where one of them is read from the wrong cell
    assert len(_math([_row(25, "4.00", "110.00")])) == 1


def test_line_item_math_skips_rows_with_unparseable_or_missing_cells():
    assert _math([{"description": f("x"), "quantity": f(None), "unit_price": f("5"), "amount": f("9")}]) == []
    assert _math([_row("abc", "5", "9")]) == []


def test_line_item_math_tolerates_rounding():
    assert _math([_row(3, "0.333", "1.00"), _row(7, "14.29", "100.00")]) == []


def test_line_item_math_is_not_blocking_and_caps_line_items():
    from app.pipeline.confidence import BLOCKING_CODES, score

    assert "line_item_math" not in BLOCKING_CODES
    fields = invoice(line_items=f([_row(3, "10.00", "45.00")], c=0.99), subtotal=f(None), tax=f(None), total=f(None))
    issues = run_validators("invoice", fields)
    out = score(fields, issues, None, True)
    assert out["line_items"].confidence <= 0.6 and "line_item_math" in out["line_items"].flags


def test_line_item_math_never_trips_on_synthetic_truth():
    import json
    from pathlib import Path

    rows = 0
    for p in sorted((Path(__file__).resolve().parents[2] / "evals" / "dataset").glob("*.json")):
        truth = json.loads(p.read_text())
        if not isinstance(truth, dict):
            continue
        items = [{k: f(v) for k, v in r.items()} for r in truth.get("line_items") or []]
        rows += len(items)
        assert _math(items) == [], p.name
    assert rows > 0


# --- till receipts: tax inside the line prices, rounded totals ------------------------------------


def receipt(lines, **over):
    """A made-up till receipt whose line prices include tax and whose totals are whole rupees."""
    d = {
        "merchant": f("Example Store"),
        "date": f("2026-03-31"),
        "currency": f("PKR"),
        "subtotal": f(450),
        "tax": f(50),
        "total": f(500),
        "line_items": f([{"amount": f(a)} for a in lines]),
    }
    d.update(over)
    return d


MISMATCHES = {"total_mismatch", "line_items_mismatch"}


def mismatches(fields, doc_type="receipt"):
    return MISMATCHES.intersection(codes(run_validators(doc_type, fields)))


@pytest.mark.parametrize("doc_type, fields", [
    ("receipt", receipt([300, 200])),
    ("invoice", invoice(line_items=f([{"amount": f(66)}, {"amount": f(44)}]))),
])
def test_line_prices_may_include_the_tax(doc_type, fields):
    assert mismatches(fields, doc_type) == set()


def test_lines_matching_neither_side_of_the_tax_are_flagged():
    assert mismatches(receipt([300, 175])) == {"line_items_mismatch"}


@pytest.mark.parametrize("lines, over", [
    (["299.70", "199.90"], {}),  # 499.60, shown as 500
    (["300.20", "200.26"], {}),  # 500.46, shown as 500
    (["250.20", "200.26"], {"tax": f(0), "total": f(450)}),  # no tax
])
def test_receipt_rounded_to_whole_units_is_accepted(lines, over):
    assert mismatches(receipt(lines, **over)) == set()


def test_rounding_covers_at_most_half_a_unit():
    assert mismatches(receipt(["299.40", "200.00"])) == {"line_items_mismatch"}


def test_receipt_with_cents_in_its_totals_gets_no_rounding():
    fields = receipt(["299.70", "200.00"], subtotal=f("450.50"), total=f("500.50"))
    assert mismatches(fields) == {"line_items_mismatch"}


# --- discount and fees ------------------------------------------------------------------------------


@pytest.mark.parametrize("over", [
    {"fees": f(1), "total": f(501)},
    {"discount": f(100), "total": f(400)},
    {"discount": f(100), "fees": f(1), "total": f(401)},
    {"tax": f(None), "discount": f(100), "total": f(350)},  # no tax printed
])
def test_discount_and_fees_explain_the_total(over):
    assert "total_mismatch" not in mismatches(receipt([300, 200], **over))


@pytest.mark.parametrize("over, names", [
    ({"total": f(501)}, {"subtotal", "tax", "total"}),  # nothing printed explains the 1
    ({"discount": f(100), "total": f(390)}, {"subtotal", "tax", "discount", "total"}),
    ({"fees": f(5), "total": f(510)}, {"subtotal", "tax", "fees", "total"}),
    ({"tax": f(None), "discount": f(100), "total": f(300)}, {"subtotal", "discount", "total"}),
])
def test_a_gap_they_do_not_explain_is_flagged(over, names):
    [issue] = [i for i in run_validators("receipt", receipt([300, 200], **over)) if i.code == "total_mismatch"]
    assert set(issue.fields) == names


def test_a_total_that_ignores_the_printed_discount_is_flagged():
    """The lines add up to the subtotal, so the discount must still come off."""
    fields = invoice(discount=f(20))
    assert mismatches(fields, "invoice") == {"total_mismatch"}


def test_the_subtotal_may_already_include_the_fees():
    fields = invoice(subtotal=f(105), fees=f(5), tax=f(10), total=f(115))
    assert mismatches(fields, "invoice") == set()
    assert mismatches({**fields, "fees": f(None)}, "invoice") == {"line_items_mismatch"}


def test_lines_may_add_up_to_the_amount_before_the_discount():
    fields = invoice(subtotal=f(80), discount=f(20), tax=f(8), total=f(88))
    assert mismatches(fields, "invoice") == set()
    assert mismatches({**fields, "discount": f(None)}, "invoice") == {"line_items_mismatch"}
